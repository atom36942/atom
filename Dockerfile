# Use official lightweight Python 3.14 base image
FROM python:3.14-slim

# Set working directory inside the container
WORKDIR /app

# Copy dependency requirements file first to leverage Docker cache
COPY requirements.txt .

# Install system-level dependencies for ODBC database connections and Microsoft ODBC Driver for SQL Server
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gnupg2 apt-transport-https ca-certificates unixodbc unixodbc-dev \
    && . /etc/os-release \
    && curl -fsSL -o /tmp/packages-microsoft-prod.deb "https://packages.microsoft.com/config/debian/${VERSION_ID}/packages-microsoft-prod.deb" \
    && dpkg -i /tmp/packages-microsoft-prod.deb \
    && rm /tmp/packages-microsoft-prod.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql17 msodbcsql18 \
    && rm -rf /var/lib/apt/lists/*

# Upgrade pip and install Python dependencies without caching packages
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Run as a non-root user that owns /app (startup resets ./tmp); the code is copied already owned by it, with no chown -R layer
RUN useradd --create-home --uid 1000 atom && chown atom /app
COPY --chown=atom . .
USER atom

# Compile bytecode once at build, so a container starts without writing .pyc files
RUN python -m compileall -q .

# Document the port that the application listens on
EXPOSE 8000

# Specify the default command to launch the application
CMD ["python", "main.py"]