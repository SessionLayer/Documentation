FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

COPY requirements.txt /opt/requirements.txt
RUN pip install --no-cache-dir -r /opt/requirements.txt

COPY decrypt_slrec.py /opt/decrypt_slrec.py
ENTRYPOINT ["python", "/opt/decrypt_slrec.py"]
