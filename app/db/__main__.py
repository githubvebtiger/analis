from app import db

db.init_db()
print("Database initialized at", db.DB_PATH)
