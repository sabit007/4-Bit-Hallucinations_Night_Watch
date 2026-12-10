FROM python:3.12-slim
WORKDIR /app
COPY night_watch/ night_watch/
ENV PORT=8000
EXPOSE 8000
CMD ["python", "night_watch/service.py"]
