FROM python:3.12-slim
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH OMP_NUM_THREADS=2 TOKENIZERS_PARALLELISM=false \
    PYTHONDONTWRITEBYTECODE=1 PORT=7860
WORKDIR /home/user/app
COPY --chown=user requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt
COPY --chown=user server.py .
EXPOSE 7860
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT} --workers 1 --threads 4 --timeout 300 --worker-tmp-dir /tmp server:app"]
