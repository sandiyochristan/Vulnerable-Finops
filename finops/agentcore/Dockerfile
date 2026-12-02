# Build for the architecture required by the selected AgentCore platform.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt requirements-auth.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-auth.txt && useradd --system --uid 10001 --no-create-home agent
COPY main.py routing.py server.py identity_verifier.py secure_bridge.py ./
USER 10001
EXPOSE 8080
CMD ["python", "main.py"]
