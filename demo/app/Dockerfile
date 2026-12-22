# demo-app: the one container the Remediation Agent is allowed to restart.
FROM python:3.13-slim
WORKDIR /app
COPY app.py .
# Run as a normal user, not root.
RUN useradd --create-home demo
USER demo
EXPOSE 8080
CMD ["python", "-u", "app.py"]
