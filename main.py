"""Point d'entrée Flask visible et conventionnel pour IMEI Control."""

import os

from app import app


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        debug=False,
    )