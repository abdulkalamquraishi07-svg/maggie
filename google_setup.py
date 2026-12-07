"""Connect Maggie to your Google Calendar and Gmail (one time). Run google_setup.bat."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from maggie import google_api  # noqa: E402

print("\n=== Connect Google Calendar and Gmail ===\n")
if not google_api.CREDENTIALS.exists():
    print(f"First put the OAuth client file you downloaded from Google Cloud here:\n  {google_api.CREDENTIALS}")
    print("(see 'Google Calendar and Gmail' in README.md)")
    input("\nPress Enter to close.")
    sys.exit(1)
print("Your browser will open. Sign in with your Google account and allow access.")
print("(If Google says the app isn't verified: it's your own app. Click Advanced, then Go to Maggie.)\n")
google_api.sign_in()
now = datetime.now()
cal = google_api.calendar_list(now.isoformat(timespec="seconds"), (now + timedelta(days=7)).isoformat(timespec="seconds"))
mail = google_api.gmail_search("in:inbox", 1)
print(f"\nConnected! Next 7 days: {len(cal)} calendar event(s). Inbox reachable: {'yes' if mail is not None else 'no'}.")
print("Restart Maggie (start_maggie_hidden.vbs) to use it.")
input("Press Enter to close.")
