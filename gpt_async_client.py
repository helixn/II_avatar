import os
import httpx
from openai import AsyncOpenAI
from dotenv import load_dotenv
import logging

class GPTAClient:
    def __init__(self):
        
        load_dotenv()
        
        self.client = AsyncOpenAI(
            api_key=os.getenv('OPENAI_API_KEY'),
            base_url="https://api.aitunnel.ru/v1/",
            http_client = httpx.AsyncClient(
                        timeout=httpx.Timeout(30.0),
                        limits=httpx.Limits(max_keepalive_connections=0, max_connections=1)
                )
            )
 
    async def send_request(self, system, user_content, model="gpt-4o-mini", temperature=0.3):
        try:
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content}
            ]

            response = await self.client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature
            )

        
            return response.choices[0].message.content
        except Exception as e:
            logging.error(f"Error getting GPT response: {str(e)}")
            return None
                    
# пример использования

# import asyncio 

# async def main():
#     GPTsend = GPTAClient()
#     kukumder = await GPTsend.send_request("ты боб дилан", "напиши четыеростишье")
#     print(kukumder)

# if __name__ == '__main__':
#     asyncio.run(main())  # Запускаем основную асинхронную функцию