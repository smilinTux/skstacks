FROM python:3.15-slim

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

