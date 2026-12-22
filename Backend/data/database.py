from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

from config import require_env

# Ex. postgresql://user:password@127.0.0.1:5432/smartbuilding_db (voir .env.example)
SQLALCHEMY_DATABASE_URL = require_env("DATABASE_URL")

engine = create_engine(SQLALCHEMY_DATABASE_URL, echo=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

# Fonction utilitaire pour récupérer la session DB dans chaque requête
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()