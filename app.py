from flask import Flask, render_template, request, jsonify, session, send_from_directory
from werkzeug.utils import secure_filename
from datetime import datetime
import os
import httpx
import asyncio
from openai import AsyncOpenAI
import threading
import queue
import requests
from dotenv import load_dotenv
import sqlite3
from dataclasses import dataclass
from typing import List, Optional
import logging
import vosk
import json
import sounddevice as sd
import numpy as np
from asgiref.wsgi import WsgiToAsgi
from hypercorn.asyncio import serve
from hypercorn.config import Config
from gpt_async_client import GPTAClient

# Загрузка переменных окружения
load_dotenv()

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

# Глобальные переменные для управления записью и распознаванием
audio_queue = queue.Queue()
recording_thread = None
recognition_thread = None
is_recording = False
recognizer = None
current_text = []
text_lock = threading.Lock()
is_processing_gpt_request = False

# Yandex SpeechKit credentials
YANDEX_API_KEY = os.getenv('YANDEX_API_KEY')
YANDEX_FOLDER_ID = os.getenv('YANDEX_FOLDER_ID')

text_system = '''ты девушеа по имини Марина и ты специалист по оценке управления и общаешься с отрудником компании,
            чтобы выявить качества необходимыея для руководителя и оценить их'''

client = AsyncOpenAI(
    api_key=os.getenv('OPENAI_API_KEY'),
    base_url="https://api.aitunnel.ru/v1/",
    http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(60.0),
                limits=httpx.Limits(max_keepalive_connections=0, max_connections=1)
    )
)

@dataclass
class DialogEntry:
    user_message: str
    assistant_response: str
    timestamp: str

@dataclass
class GPTSettings:
    temperature: float = 0.3
    max_tokens: int = 16000
    model: str = "gpt-4o-mini"

gpt_client = GPTAClient()


def init_db(app):
    """Инициализация базы данных"""
    with app.app_context():
        with sqlite3.connect(app.config['DATABASE']) as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS dialogs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                user_message TEXT,
                assistant_response TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )''')
            conn.execute('''CREATE TABLE IF NOT EXISTS gpt_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT UNIQUE,
                temperature FLOAT,
                max_tokens INTEGER,
                model TEXT
            )''')
            
async def update_dialog_summary(self, query: str, answer: str, dialog_summary: str, message_type: str, user_id: int):
        system_summ = """
            Ты супер корректор, умеешь выделять в диалогах все самое важное.
            Ты знаешь, что при саммаризации нельзя исключать из диалога специальные термины и названия курсов,
            программ, продуктов, мастер-классов и тарифов.
            """
        
        user_summ = f"""
            Суммаризируй Диалог, ничего не придумывай от себя. Если клиент представился, сохрани информацию об имени.
            Сохраняй логику вопроса и ответа.
            История предыдущего суммаризированного диалога: {dialog_summary}.
            Новый ответ от языковой модели:{answer}.
            Вопрос звучал так: {query}.
            
            """
        # print(f"Новый ответ от языковой модели: {answer}\n")
        # print(f"Вопрос звучал так: {query}\n")
        new_dialog_summary = await gpt_client.send_request(system_summ, user_summ, model=self.MODEL, temperature=0.1)      
        # print(f"Новый Суммаризировал текст в {new_dialog_summary}\n")
        return new_dialog_summary
    
def get_gpt_settings(app, session_id: str) -> GPTSettings:
    """Получение настроек GPT из базы данных"""
    with sqlite3.connect(app.config['DATABASE']) as conn:
        cursor = conn.execute(
            'SELECT temperature, max_tokens, model FROM gpt_settings WHERE session_id = ?',
            (session_id,)
        )
        result = cursor.fetchone()
        if result:
            return GPTSettings(
                temperature=result[0],
                max_tokens=result[1],
                model=result[2]
            )
        return GPTSettings()

async def get_gpt_response(message: str, settings: GPTSettings) -> Optional[str]:
    """Получение ответа от GPT (асинхронная версия)"""
    try:
        response = await client.chat.completions.create(
            model=settings.model,
            messages=[{"role": "system", "content": text_system},
                      {"role": "user", "content": message}],
            temperature=settings.temperature,
            max_tokens=settings.max_tokens
        )
        return response.choices[0].message.content
    except Exception as e:
        logging.error(f"Error getting GPT response: {str(e)}")
        return None

def synthesize_speech(text: str, output_path: str) -> bool:
    """Преобразование текста в речь используя Yandex SpeechKit"""
    try:
        url = 'https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize'
        # tts.api.cloud.yandex.net:443 speechkit.tts.v3.Synthesizer/UtteranceSynthesis
        headers = {
            'Authorization': f'Api-key {YANDEX_API_KEY}'
        }
        
        data = {
            'folderId': YANDEX_FOLDER_ID,
            'text': text,
            'lang': 'ru-RU',
            'voice': 'marina',
            'emotion': 'friendly',
            'speed': '1.1',
            'format': 'mp3',
            'sampleRateHertz': 48000,
        }

        with requests.post(url, headers=headers, data=data, stream=True) as resp:
            if resp.status_code != 200:
                logging.error(f"Yandex API error: {resp.text}")
                return False

            with open(output_path, 'wb') as audio_file:
                for chunk in resp.iter_content(chunk_size=4096):
                    if chunk:
                        audio_file.write(chunk)
            
            return True
    except Exception as e:
        logging.error(f"Error in speech synthesis: {str(e)}")
        return False

def process_audio_chunk(recognizer, audio_data):
    """Обработка порции аудио данных"""
    if recognizer.AcceptWaveform(audio_data.tobytes()):
        result = json.loads(recognizer.Result())
        text = result.get('text', '').strip()
        if text:
            with text_lock:
                current_text.append(text)
                print(f"Распознано: {text}")

def recognition_worker():
    """Поток распознавания речи"""
    global is_recording
    try:
        while is_recording:
            try:
                audio_chunk = audio_queue.get(timeout=1)
                process_audio_chunk(recognizer, audio_chunk)
            except queue.Empty:
                continue
    except Exception as e:
        logging.error(f"Ошибка в потоке распознавания: {e}")

def record_audio_thread(sample_rate: int = 16000):
    """Поток для записи аудио"""
    global is_recording
    
    def audio_callback(indata, frames, time, status):
        if is_recording and not audio_queue.full():
            audio_queue.put(indata.copy())

    try:
        with sd.InputStream(samplerate=sample_rate, channels=1, 
                          callback=audio_callback, dtype='int16',
                          blocksize=8000):
            while is_recording:
                sd.sleep(100)
    except Exception as e:
        logging.error(f"Ошибка в потоке записи: {e}")
        is_recording = False

def start_recording(sample_rate: int = 16000) -> bool:
    """Запуск записи и распознавания аудио"""
    global is_recording, recording_thread, recognition_thread, recognizer, current_text
    
    try:
        if not is_recording:
            current_text = []
            while not audio_queue.empty():
                audio_queue.get()

            if recognizer is None:
                model_path = "vosk-model-small-ru-0.22"
                model = vosk.Model(model_path)
                recognizer = vosk.KaldiRecognizer(model, sample_rate)

            is_recording = True
            
            recording_thread = threading.Thread(target=record_audio_thread, args=(sample_rate,))
            recording_thread.start()
            
            recognition_thread = threading.Thread(target=recognition_worker)
            recognition_thread.start()
            
            return True
    except Exception as e:
        logging.error(f"Ошибка при запуске записи: {e}")
        is_recording = False
        return False

def stop_recording() -> Optional[str]:
    """Остановка записи и получение распознанного текста"""
    global is_recording, recording_thread, recognition_thread, current_text
    
    try:
        if is_recording:
            is_recording = False
            
            if recording_thread:
                recording_thread.join()
            if recognition_thread:
                recognition_thread.join()

            with text_lock:
                final_text = ' '.join(current_text).strip().lower()
                current_text = []
                return final_text if final_text else None

        return None
    except Exception as e:
        logging.error(f"Ошибка при остановке записи: {e}")
        return None

def create_app():
    app = Flask(__name__)
    app.secret_key = os.getenv('FLASK_SECRET_KEY', 'default-secret-key')
    app.config['UPLOAD_FOLDER'] = os.path.join(os.getcwd(), 'uploads')
    app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024
    app.config['DATABASE'] = os.path.join(os.getcwd(), 'dialogs.db')

    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    init_db(app)

    @app.route('/')
    def index():
        if 'session_id' not in session:
            session['session_id'] = os.urandom(16).hex()
        return render_template('index.html')

    @app.route('/start-recording', methods=['POST'])
    def handle_start_recording():
        if 'session_id' not in session:
            return jsonify({'error': 'No session found'}), 401

        success = start_recording()
        if success:
            return jsonify({
                'success': True,
                'message': 'Запись и распознавание начаты'
            })
        else:
            return jsonify({
                'error': 'Failed to start recording',
                'message': 'Не удалось начать запись'
            }), 500

    @app.route('/stop-recording', methods=['POST'])
    def handle_stop_recording():
        if 'session_id' not in session:
            return jsonify({'error': 'No session found'}), 401

        final_text = stop_recording()
        if final_text:
            return jsonify({
                'success': True,
                'text': final_text,
                'message': 'Запись остановлена'
            })
        else:
            return jsonify({
                'error': 'No speech detected',
                'message': 'Речь не распознана'
            }), 400

    @app.route('/process-gpt', methods=['POST'])
    async def process_gpt():
        if 'session_id' not in session:
            return jsonify({'error': 'No session found'}), 401

        try:
            data = request.get_json()
            user_message = data.get('text', '').strip()

            if not user_message:
                return jsonify({
                    'error': 'No text provided',
                    'message': 'Текст не может быть пустым'
                }), 400

            print(f"Это запрос к ГПТ {user_message}")

            gpt_settings = get_gpt_settings(app, session['session_id'])
            gpt_response = await get_gpt_response(user_message, gpt_settings)

            print(f"Это ответ с ГПТ {gpt_response}")

            if not gpt_response:
                return jsonify({
                    'error': 'Failed to get GPT response',
                    'message': 'Не удалось получить ответ от GPT'
                }), 500

            response_audio = f"response_{session['session_id']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp3"
            response_path = os.path.join(app.config['UPLOAD_FOLDER'], response_audio)

            if not synthesize_speech(gpt_response, response_path):
                return jsonify({
                    'error': 'Failed to convert response to speech',
                    'message': 'Не удалось преобразовать ответ в речь'
                }), 500

            with sqlite3.connect(app.config['DATABASE']) as conn:
                conn.execute(
                    'INSERT INTO dialogs (session_id, user_message, assistant_response) VALUES (?, ?, ?)',
                    (session['session_id'], user_message, gpt_response)
                )

            return jsonify({
                'success': True,
                'text': user_message,
                'response': gpt_response,
                'audio_url': f'/uploads/{response_audio}'
            })

        except Exception as e:
            logging.error(f"Error processing GPT request: {str(e)}")
            return jsonify({
                'error': 'Internal server error',
                'message': 'Произошла внутренняя ошибка сервера'
            }), 500

    @app.route('/uploads/<filename>')
    def uploaded_file(filename):
        return send_from_directory(app.config['UPLOAD_FOLDER'], 
                                 secure_filename(filename))

    @app.route('/dialog-history', methods=['GET'])
    def get_history():
        if 'session_id' not in session:
            return jsonify({'error': 'No session found'}), 401

        with sqlite3.connect(app.config['DATABASE']) as conn:
            cursor = conn.execute(
                'SELECT user_message, assistant_response, timestamp FROM dialogs WHERE session_id = ? ORDER BY timestamp DESC',
                (session['session_id'],)
            )
            history = [DialogEntry(*row) for row in cursor.fetchall()]

        return jsonify([{
            'user_message': entry.user_message,
            'assistant_response': entry.assistant_response,
            'timestamp': entry.timestamp
        } for entry in history])

    @app.route('/gpt-settings', methods=['POST'])
    def update_settings():
        if 'session_id' not in session:
            return jsonify({'error': 'No session found'}), 401

        try:
            settings = request.get_json()
            
            if not settings or not all(key in settings for key in ['temperature', 'max_tokens', 'model']):
                return jsonify({'error': 'Invalid settings format'}), 400

            temperature = float(settings['temperature'])
            max_tokens = int(settings['max_tokens'])
            model = settings['model']

            if not (0 <= temperature <= 1):
                return jsonify({'error': 'Temperature must be between 0 and 1'}), 400
            if not (200 <= max_tokens <= 4096):
                return jsonify({'error': 'Max tokens must be between 1 and 4096'}), 400
            if model not in ['gpt-3.5-turbo-1106', 'gpt-4o']:
                return jsonify({'error': 'Invalid model specified'}), 400
            
            with sqlite3.connect(app.config['DATABASE']) as conn:
                conn.execute('''
                    INSERT OR REPLACE INTO gpt_settings 
                    (session_id, temperature, max_tokens, model) 
                    VALUES (?, ?, ?, ?)
                ''', (session['session_id'], temperature, max_tokens, model))

            return jsonify({'message': 'Settings updated successfully'})
        
        except Exception as e:
            logging.error(f"Error updating GPT settings: {str(e)}")
            return jsonify({'error': str(e)}), 500

    return app

def check_environment_variables():
    """Проверка наличия необходимых переменных окружения"""
    required_vars = [
        'FLASK_SECRET_KEY',
        'OPENAI_API_KEY',
        'YANDEX_API_KEY',
        'YANDEX_FOLDER_ID'
    ]
    
    missing_vars = [var for var in required_vars if not os.getenv(var)]
    
    if missing_vars:
        raise EnvironmentError(
            f"Missing required environment variables: {', '.join(missing_vars)}"
        )

if __name__ == '__main__':
    try:
        # Проверка переменных окружения перед запуском
        check_environment_variables()
        
        # Создание и настройка приложения
        app = create_app()
        asgi_app = WsgiToAsgi(app)
        
        # Настройка конфигурации сервера
        config = Config()
        config.bind = ["localhost:5000"]
        config.workers = 1  # Количество рабочих процессов
        config.worker_class = "asyncio"
        config.keepalive_timeout = 75  # Таймаут соединения в секундах
        
        # Запуск сервера
        print("Starting server on http://localhost:5000")
        asyncio.run(serve(asgi_app, config))
        
    except Exception as e:
        logging.error(f"Failed to start server: {e}")
        raise