FROM mcr.microsoft.com/playwright/python:v1.65.3-noble

WORKDIR /app
COPY requirements-browser.txt /app/requirements-browser.txt
RUN pip install --no-cache-dir -r /app/requirements-browser.txt
COPY pulsar/spokeo_container.py /app/spokeo_container.py
COPY pulsar/private_browser_proxy.py /app/private_browser_proxy.py
ENV HOME=/tmp PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python", "/app/spokeo_container.py"]
