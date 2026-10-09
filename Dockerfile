FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# unbuffered so Railway's log viewer shows lines as they happen
ENV PYTHONUNBUFFERED=1
CMD ["python", "main.py"]
