FROM python:3.11-slim

WORKDIR /app

# Yalnız CPU'lu torch: CUDA paketleri imaja girmesin (x86 ve ARM'de aynı)
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ .

# ChromaDB'yi build sırasında oluştur (LLM_API_KEY gerekmez, local embedding)
RUN python build_knowledge_base.py

EXPOSE 7860
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "7860"]
