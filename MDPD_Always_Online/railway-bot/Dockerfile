FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY mdpd_discord.py builder.js .
RUN python -m py_compile mdpd_discord.py && python mdpd_discord.py --self-test
CMD ["python", "-u", "mdpd_discord.py"]
