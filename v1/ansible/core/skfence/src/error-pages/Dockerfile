FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

# Note: no Docker client library or socket mount: cluster information is read
# over HTTP from the read-only Docker API proxy named by SOCKET_PROXY_URL

# Install Python dependencies
RUN pip install --no-cache-dir psutil

# Create app directory
WORKDIR /app

# Copy application files
COPY server.py /app/
COPY error.html /app/error.html

# Make server executable
RUN chmod +x /app/server.py

# Expose port
EXPOSE 8080

# Run server
CMD ["python3", "/app/server.py"]

