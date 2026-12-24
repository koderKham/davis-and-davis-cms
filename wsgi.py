from dotenv import load_dotenv

load_dotenv()

from casefile import create_app  # noqa: E402

app = create_app()
