FROM ghcr.io/sessionlayer/mirror:python-3.13-slim-168d3a5d10f2@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

COPY requirements.txt /opt/requirements.txt
RUN pip install --no-cache-dir -r /opt/requirements.txt

COPY decrypt_slrec.py /opt/decrypt_slrec.py
ENTRYPOINT ["python", "/opt/decrypt_slrec.py"]
