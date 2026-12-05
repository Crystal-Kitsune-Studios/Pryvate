FROM mcr.microsoft.com/playwright/python@sha256:bdd953ace6470259804a5bfdb41b94dd6d3dbae95eb7652194918717d6d23b86

WORKDIR /app
COPY requirements-browser.txt /app/requirements-browser.txt
RUN pip install --no-cache-dir -r /app/requirements-browser.txt
COPY pulsar/spokeo_container.py /app/spokeo_container.py
COPY pulsar/private_browser_proxy.py /app/private_browser_proxy.py
ENV HOME=/tmp PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python", "/app/spokeo_container.py"]
