import os
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
client = OpenAI(api_key=os.getenv("DEEPSEEK_API_KEY"), base_url="https://api.deepseek.com")

r = client.chat.completions.create(
    model="deepseek-flash",
    messages=[
        {"role": "system", "content": "Извлеки из текста банк, тип кредита, сумму и дату. Ответь JSON."},
        {"role": "user", "content": "Альфа, весной 2025, потреб, 400 тысяч, ещё плачу"},
    ],
    extra_body={"thinking": {"type": "disabled"}},
)
print(r.choices[0].message.content)
print(r.usage)