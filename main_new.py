#!/usr/bin/env python3
from dotenv import load_dotenv

import uvicorn
from app import app
from core.config import settings

load_dotenv()

if __name__ == "__main__":
    uvicorn.run(app, host=settings.HOST, port=settings.PORT, log_level="info")
