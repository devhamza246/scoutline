FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml constraints.txt README.md ./
COPY app ./app
COPY eval ./eval
COPY ui ./ui
COPY ui/.streamlit ./.streamlit
RUN pip install ".[ui]" -c constraints.txt && useradd --create-home --uid 10003 scoutline
RUN python ui/page_head.py
USER scoutline
EXPOSE 8000 8501
CMD ["uvicorn", "app.api:get_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
