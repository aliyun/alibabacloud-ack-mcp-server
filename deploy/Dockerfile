
# kubectl source image (BuildKit does not expand variables in COPY --from,
# so the pinned image is pulled as a named stage instead)
ARG KUBECTL_VERSION=v1.38.0
ARG KUBECTL_DIGEST=sha256:7e9c684fa950b451d3e0a1a70f58ed5896873280819abdf83987bddbac65e9c5

# Stage 1: Builder - Install dependencies
FROM --platform=$TARGETPLATFORM python:3.12-slim as builder

# multi arch build
ARG TARGETPLATFORM
ARG BUILDPLATFORM
ARG BUILDARCH
ARG TARGETARCH
RUN echo "I am running on $BUILDPLATFORM $BUILDARCH, building for $TARGETPLATFORM $TARGETARCH"

# Set working directory
WORKDIR /app
# Copy dependency definition files
COPY requirements.txt pyproject.toml ./

# Install dependencies using requirements.txt
# This leverages Docker's layer caching, so dependencies are only re-installed
# if the requirements.txt changes.
RUN pip install --no-cache-dir -r requirements.txt

# Stage 2: kubectl image - official, version- and digest-pinned source for the kubectl binary
FROM registry.k8s.io/kubectl:${KUBECTL_VERSION}@${KUBECTL_DIGEST} AS kubectl-image

# Stage 3: Final image - Create the production image
FROM --platform=$TARGETPLATFORM python:3.12-slim

# multi arch build
ARG TARGETPLATFORM
ARG BUILDPLATFORM
ARG BUILDARCH
ARG TARGETARCH

# Set working directory
WORKDIR /app
# Copy the application source code
COPY src/ ./src/

# Copy installed dependencies from the builder stage
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Upgrade pip in the final image to pick up security fixes (CVE-2025-8869, CVE-2026-1703,
# CVE-2026-13346, CVE-2026-3219, CVE-2026-6357, CVE-2026-8643)
RUN pip install --no-cache-dir --upgrade "pip==26.3.1"

# Install kubectl and other required tools
# Install runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install kubectl by copying from the named kubectl stage
COPY --from=kubectl-image /bin/kubectl /usr/local/bin/kubectl

# Verify kubectl installation
RUN kubectl version --client

# Create a non-root user for security
# Create user with home directory and proper permissions
RUN groupadd -r -g 1001 appuser && \
    useradd -r -u 1001 -g appuser -m -d /home/appuser appuser && \
    mkdir -p /home/appuser/.kube /home/appuser/.cache && \
    chown -R appuser:appuser /app /home/appuser

# Ensure kubectl is executable by appuser
# kubectl is installed in /usr/local/bin which is already in PATH
# No additional permissions needed as it's already chmod +x in previous step

USER appuser

# Set environment variables for kubectl cache and config
ENV KUBECONFIG=/home/appuser/.kube/config
ENV KUBECTL_CACHE_DIR=/home/appuser/.cache/kubectl

# Set Python path to include src directory
ENV PYTHONPATH=/app/src:$PYTHONPATH
ENV PYTHONUNBUFFERED=1

# Expose the port the app runs on
EXPOSE 8000

# Command to run the application
# Default to localhost binding for security. Override with --host flag for network access.
# For production deployments requiring network access, use --host 0.0.0.0 with proper
# authentication and Origin validation (--allowed-origins).
CMD ["python", "-m", "main_server", "--transport", "http", "--host", "127.0.0.1", "--port", "8000"]

# how to run
# docker run -e ACCESS_KEY_ID=<your-access-key-id> -e ACCESS_KEY_SECRET=<your-access-key-secret> -p 8000:8000 ack-mcp-server:1.0 python -m main_server --transport http --host 0.0.0.0 --port 8000 --allowed-origins <your-allowed-origin>
# Add --allow-write flag if mutating operations (create/update/delete) are needed