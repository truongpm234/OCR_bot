web: uvicorn app.main:app --host 0.0.0.0 --port $PORT
# Render Blueprint (render.yaml) is the source of truth for deployment and
# defines two services: the FastAPI backend and the Telegram bot. Keep these in
# sync if you deploy with a Procfile instead.
bot: python initbot.py

