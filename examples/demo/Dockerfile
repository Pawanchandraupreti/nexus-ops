FROM nexus-ops-backend:latest

WORKDIR /app
COPY demo_service.py ./demo_service.py
USER 10001:10001
ENTRYPOINT ["python", "/app/demo_service.py"]
