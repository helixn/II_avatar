let isRecording = false;
let transcribedText = null;

const recordButton = document.getElementById('recordButton');
const statusDisplay = document.getElementById('status');
const responseText = document.getElementById('response-text');

// Обработчик клика по кнопке
recordButton.addEventListener('click', async () => {
    if (!isRecording) {
        // Начало записи
        try {
            const response = await fetch('/start-recording', {
                method: 'POST'
            });
            const data = await response.json();
            
            if (data.success) {
                isRecording = true;
                recordButton.classList.add('recording');
                statusDisplay.textContent = 'Идет запись и распознавание... Нажмите кнопку еще раз для остановки.';
            } else {
                throw new Error(data.message || 'Ошибка начала записи');
            }
        } catch (error) {
            console.error('Ошибка:', error);
            statusDisplay.textContent = 'Ошибка: ' + error.message;
        }
    } else {
        // Остановка записи
        try {
            const stopResponse = await fetch('/stop-recording', {
                method: 'POST'
            });
            const stopData = await stopResponse.json();
            
            if (stopData.success) {
                isRecording = false;
                recordButton.classList.remove('recording');
                statusDisplay.textContent = 'Запись остановлена. Отправка в GPT...';
                
                // Отправляем распознанный текст в GPT
                const gptResponse = await fetch('/process-gpt', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({
                        text: stopData.text
                    })
                });
                
                const gptData = await gptResponse.json();
                
                if (gptData.success) {
                    responseText.textContent = gptData.response;
                    responseText.classList.remove('hidden');
                    statusDisplay.textContent = 'Ответ получен';

                    if (gptData.audio_url) {
                        const audio = new Audio(gptData.audio_url);
                        audio.play();
                    }

                    addToHistory(stopData.text, gptData.response);
                } else {
                    throw new Error(gptData.message || 'Ошибка обработки GPT');
                }
            } else {
                throw new Error(stopData.message || 'Ошибка остановки записи');
            }
        } catch (error) {
            console.error('Ошибка:', error);
            statusDisplay.textContent = 'Ошибка: ' + error.message;
            isRecording = false;
            recordButton.classList.remove('recording');
        }
    }
});

// Добавление в историю диалога
function addToHistory(question, response) {
    const historyContainer = document.getElementById('dialogHistory');
    const entry = document.createElement('div');
    entry.className = 'dialog-entry';
    entry.innerHTML = `
        <div class="question">Вы: ${question}</div>
        <div class="answer">AI: ${response}</div>
    `;
    historyContainer.appendChild(entry);
    historyContainer.scrollTop = historyContainer.scrollHeight;
}

// Инициализация 3D аватара
function setupAvatar() {
    const container = document.getElementById('avatar-container');
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(75, container.clientWidth / container.clientHeight, 0.1, 1000);
    const renderer = new THREE.WebGLRenderer({ antialias: true });
    
    renderer.setSize(container.clientWidth, container.clientHeight);
    container.appendChild(renderer.domElement);
    
    const ambientLight = new THREE.AmbientLight(0xffffff, 0.5);
    scene.add(ambientLight);
    
    const directionalLight = new THREE.DirectionalLight(0xffffff, 1);
    directionalLight.position.set(5, 5, 5);
    scene.add(directionalLight);

    let goomba;
    const loader = new THREE.GLTFLoader();
    
    loader.load('/static/models/blackwidow.glb', 
        (gltf) => {
            goomba = gltf.scene;
            goomba.scale.set(5, 5, 5);
            scene.add(goomba);
        }, 
        (xhr) => {
            console.log((xhr.loaded / xhr.total * 100) + '% загружено');
        },
        (error) => {
            console.error('Ошибка загрузки модели:', error);
        }
    );

    camera.position.z = 2;
    
    const mouse = new THREE.Vector2();
    
    function onMouseMove(event) {
        const rect = container.getBoundingClientRect();
        mouse.x = ((event.clientX - rect.left) / container.clientWidth) * 2 - 1;
        mouse.y = ((event.clientY - rect.top) / container.clientHeight) * 2 - 1;
    }

    window.addEventListener('mousemove', onMouseMove);

    function animate() {
        requestAnimationFrame(animate);
        
        if (goomba) {
            const targetRotationY = mouse.x * Math.PI * 0.1;
            const targetRotationX = mouse.y * Math.PI * 0.1;
            
            goomba.rotation.y += (targetRotationY - goomba.rotation.y) * 0.05;
            goomba.rotation.x += (targetRotationX - goomba.rotation.x) * 0.05;
        }
        
        renderer.render(scene, camera);
    }

    function onWindowResize() {
        camera.aspect = container.clientWidth / container.clientHeight;
        camera.updateProjectionMatrix();
        renderer.setSize(container.clientWidth, container.clientHeight);
    }

    window.addEventListener('resize', onWindowResize);
    animate();
}

// Инициализация при загрузке страницы
document.addEventListener('DOMContentLoaded', () => {
    setupAvatar();
    
    // Инициализация панели настроек
    const header = document.querySelector('.settings-header');
    const content = document.querySelector('.settings-content');
    const arrow = document.querySelector('.arrow');
    const temperatureInput = document.getElementById('temperature');
    const temperatureValue = document.getElementById('temperatureValue');

    // Обработчик клика по заголовку настроек
    header.addEventListener('click', function() {
        content.classList.toggle('active');
        arrow.classList.toggle('active');
    });

    // Обновление значения температуры
    temperatureInput.addEventListener('input', function() {
        temperatureValue.textContent = this.value;
    });
});