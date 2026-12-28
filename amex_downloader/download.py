"""Download Amex AU transaction CSVs using a locally authenticated browser."""
import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def default_profile_dir():
    """Dedicated browser profile folder (holds the signed-in session)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "AmexAUDownloader" / "browser"


HERE = Path(__file__).resolve().parent
LOGIN_URL = "https://www.americanexpress.com/en-au/account/login"
RECIPE = HERE / "recipe.json"
CREDENTIALS = Path(os.environ.get("AMEX_CREDENTIALS_FILE", str(HERE / "credentials.json"))).expanduser()
OUTPUT = HERE.parent / "amex_statements" / "csv"
PROFILE = default_profile_dir()


def amex_url(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (host == "americanexpress.com" or host.endswith(".americanexpress.com")) and parts.username is None and parts.password is None and parts.port in (None, 443)


def clean_url(url):
    if not amex_url(url):
        raise ValueError("The page is outside the American Express HTTPS domain.")
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def load_credentials():
    if not CREDENTIALS.exists():
        raise RuntimeError("Copy credentials.example.json to credentials.json and fill it in.")
    data = json.loads(CREDENTIALS.read_text(encoding="utf-8-sig"))
    if not all(isinstance(data.get(k), str) and data[k] for k in ("username", "password")):
        raise RuntimeError("Set username and password in credentials.json.")
    return data


async def try_login(page, credentials):
    await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    # Some sessions redirect straight to the dashboard.
    password = page.locator('input[type="password"]:visible').first
    try:
        await password.wait_for(state="visible", timeout=12000)
    except Exception:
        return
    if not amex_url(page.url):
        raise RuntimeError("Refusing to enter credentials outside the Amex domain.")
    username = page.locator('input[autocomplete="username"]:visible, input[name="UserID"]:visible, input[name="userID"]:visible, input[id="eliloUserID"]:visible, input[id="userId"]:visible').first
    if not await username.count():
        print("Login fields were not recognised. Please sign in manually in the browser.")
        return
    await username.fill(credentials["username"])
    if not amex_url(page.url):
        raise RuntimeError("Refusing to enter credentials outside the Amex domain.")
    await password.fill(credentials["password"])
    submit = page.get_by_role("button", name="Log In", exact=False).first
    if await submit.count():
        await submit.click(timeout=15000)
    else:
        print("Please submit the login form in the browser.")


# Record only navigation clicks and select changes during explicit setup.
# Input text, passwords and page contents are never recorded.
RECORDER = r"""() => {
  if (window.__amexRecorderInstalled) return;
  if (location.protocol !== 'https:' || !(location.hostname === 'americanexpress.com' || location.hostname.endsWith('.americanexpress.com'))) return;
  window.__amexRecorderInstalled = true;
  function selector(el) {
    if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1)
      return '#' + CSS.escape(el.id);
    for (const attr of ['data-testid', 'data-test', 'aria-label']) {
      const val = el.getAttribute(attr);
      if (val) {
        const s = el.tagName.toLowerCase() + '[' + attr + '=' + JSON.stringify(val) + ']';
        try { if (document.querySelectorAll(s).length === 1) return s; } catch (_) {}
      }
    }
    const path = [];
    while (el && el.nodeType === 1 && el !== document.body) {
      const tag = el.tagName.toLowerCase();
      const siblings = [...el.parentElement.children].filter(x => x.tagName === el.tagName);
      path.unshift(tag + ':nth-of-type(' + (siblings.indexOf(el) + 1) + ')');
      el = el.parentElement;
    }
    return 'body > ' + path.join(' > ');
  }
  document.addEventListener('click', e => {
    const el = e.target.closest('button, a, [role="button"], [role="menuitem"], [role="tab"]');
    if (el && !el.closest('input, select, textarea'))
      window.amexRecord({type:'click', selector:selector(el)}).catch(() => {});
  }, true);
  document.addEventListener('change', e => {
    if (e.target.tagName === 'SELECT')
      window.amexRecord({type:'select', selector:selector(e.target), value:e.target.value}).catch(() => {});
  }, true);
}"""


async def save_download(download):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    temp = OUTPUT / ("download-" + os.urandom(8).hex() + ".tmp")
    try:
        await download.save_as(str(temp))
        content = temp.read_bytes()
        name = download.suggested_filename
        if not name.lower().endswith(".csv") or not content:
            raise RuntimeError("The downloaded file was not a non-empty CSV. Check the export selection.")
        digest = hashlib.sha256(content).hexdigest()
        target = OUTPUT / ("amex-" + digest[:20] + ".csv")
        if not target.exists():
            temp.replace(target)
        print("CSV saved:", target)
        return target
    finally:
        temp.unlink(missing_ok=True)


async def setup(context, page):
    print("Finish signing in and complete any verification in the browser.")
    await asyncio.to_thread(input, "Navigate to the dashboard, then press Enter here to start recording: ")
    start_url = clean_url(page.url)
    actions = []
    recording = True

    async def record(source, action):
        if recording and source["page"] == page and amex_url(source["frame"].url):
            actions.append(action)

    await context.expose_binding("amexRecord", record)
    await context.add_init_script("(" + RECORDER + ")()")
    await page.evaluate(RECORDER)
    print("In the browser, navigate to transaction history and download the CSV. Recording ends when the download starts.")
    download = await page.wait_for_event("download", timeout=600000)
    await page.wait_for_timeout(400)
    recording = False
    await save_download(download)
    if not actions:
        raise RuntimeError("No export clicks were recorded. Run setup again.")
    RECIPE.write_text(json.dumps({"start_url": start_url, "actions": actions}, indent=2), encoding="utf-8")
    print("Setup saved:", RECIPE)


async def run(page, credentials):
    if not RECIPE.exists():
        raise RuntimeError("Run python download.py --setup first.")
    recipe = json.loads(RECIPE.read_text(encoding="utf-8"))
    start = recipe["start_url"]
    if not amex_url(start):
        raise RuntimeError("Invalid start URL in recipe.json.")
    await page.goto(start, wait_until="domcontentloaded", timeout=60000)
    if amex_url(page.url) and "/login" in urlsplit(page.url).path.lower():
        await try_login(page, credentials)
        try:
            await page.wait_for_url(lambda url: amex_url(str(url)) and clean_url(str(url)).rstrip("/") == clean_url(start).rstrip("/"), timeout=15000)
        except Exception:
            raise RuntimeError("Sign-in or verification is required. Run with --login.") from None
    if not amex_url(page.url) or clean_url(page.url).rstrip("/") != clean_url(start).rstrip("/"):
        raise RuntimeError("Session needs sign-in or verification. Run with --setup or --headed and sign in again.")
    download_task = asyncio.create_task(page.wait_for_event("download", timeout=90000))
    try:
        for action in recipe["actions"]:
            if not amex_url(page.url):
                raise RuntimeError("Stopped outside the Amex domain.")
            locator = page.locator(action["selector"])
            if action["type"] == "click":
                await locator.click(timeout=20000)
            elif action["type"] == "select":
                await locator.select_option(action["value"], timeout=20000)
            else:
                raise RuntimeError("Unknown recorded action.")
        download = await download_task
        await save_download(download)
    finally:
        if not download_task.done():
            download_task.cancel()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", action="store_true", help="Record the export steps interactively")
    parser.add_argument("--login", action="store_true", help="Refresh the browser session interactively")
    parser.add_argument("--headed", action="store_true", help="Show the browser during a normal run")
    args = parser.parse_args()
    credentials = load_credentials()
    from playwright.async_api import async_playwright
    PROFILE.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(str(PROFILE), headless=not (args.setup or args.login or args.headed), accept_downloads=True)
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            if args.setup:
                await try_login(page, credentials)
                await setup(context, page)
            elif args.login:
                await try_login(page, credentials)
                await asyncio.to_thread(input, "Complete sign-in and verification, then press Enter to save the session: ")
            else:
                if not RECIPE.exists():
                    raise RuntimeError("Run python download.py --setup first.")
                await run(page, credentials)
        finally:
            await context.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Playwright exceptions can include page details. Avoid printing call logs.
        if isinstance(exc, (RuntimeError, ValueError, FileNotFoundError)):
            print("Error:", exc)
        else:
            print("Download failed. Check the browser/session or rerun with --setup.")
        raise SystemExit(1)
