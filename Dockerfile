FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tracker ./tracker
COPY static ./static
COPY run.py .

ENV HMT_TRACKER_HOST=0.0.0.0
ENV HMT_TRACKER_PORT=8765
ENV HMT_TRACKER_DATA_DIR=/app/data

EXPOSE 8765
VOLUME ["/app/data"]

CMD ["python", "run.py", "--no-browser"]
