"""Verify that .env values are loaded into the environment."""
import os
from dotenv import load_dotenv

load_dotenv()

client_id = os.getenv("CF_ACCESS_CLIENT_ID", "")
client_secret = os.getenv("CF_ACCESS_CLIENT_SECRET", "")

print("=== Dotenv Load Check ===")
print(f"CF_ACCESS_CLIENT_ID set: {bool(client_id)}")
print(f"CF_ACCESS_CLIENT_SECRET set: {bool(client_secret)}")

if client_id:
    print(f"CF_ACCESS_CLIENT_ID value: {client_id[:8]}...{client_id[-4:]} (len={len(client_id)})")
else:
    print("CF_ACCESS_CLIENT_ID value: (EMPTY)")

if client_secret:
    print(f"CF_ACCESS_CLIENT_SECRET value: {client_secret[:8]}...{client_secret[-4:]} (len={len(client_secret)})")
else:
    print("CF_ACCESS_CLIENT_SECRET value: (EMPTY)")

if client_id and client_secret:
    print("\n✅ Both credentials are loaded from .env")
else:
    print("\n❌ One or both credentials are missing — check .env file")
