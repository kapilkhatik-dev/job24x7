FROM python:3.13-slim
WORKDIR /opt/job24x7
COPY pyproject.toml README.md LICENSE ./
COPY job24x7 ./job24x7
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 job24x7 && \
    install -d -o job24x7 -g job24x7 -m 0700 /data
USER job24x7
ENV JOB24X7_HOME=/data PYTHONUNBUFFERED=1
VOLUME ["/data"]
ENTRYPOINT ["job24x7"]
CMD ["watch"]
