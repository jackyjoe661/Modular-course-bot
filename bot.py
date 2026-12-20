import os
import random
import time
import urllib.request

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

COURSE_URL = os.getenv("COURSE_URL", "https://dgsstcwlms.advacademy.in/")
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
TEMPLATE_PATH = os.getenv("TEMPLATE_PATH", "next_btn.png")

MIN_WAIT_SECONDS = int(os.getenv("MIN_WAIT_SECONDS", "600"))   # 10 min
MAX_WAIT_SECONDS = int(os.getenv("MAX_WAIT_SECONDS", "1500"))  # 25 min
MAX_STEPS = int(os.getenv("MAX_STEPS", "200"))
MATCH_THRESHOLD = float(os.getenv("MATCH_THRESHOLD", "0.78"))
MANUAL_LOGIN_WAIT = os.getenv("MANUAL_LOGIN_WAIT", "0") == "1"
CHROME_BINARY = os.getenv("CHROME_BINARY", "").strip()

VERIFY_KEYWORDS = (
    "face verification",
    "face scan",
    "biometric",
    "proctor",
    "kyc",
    "liveness",
    "webcam",
    "captcha",
)


def send_ntfy(title: str, message: str, priority: str = "default") -> None:
    if not NTFY_TOPIC:
        print(f"[NTFY SKIPPED] {title}: {message}")
        return
    url = f"{NTFY_SERVER}/{NTFY_TOPIC}"
    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        method="POST",
        headers={
            "Title": title,
            "Priority": priority,
            "Content-Type": "text/plain; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except Exception as exc:
        print(f"[NTFY ERROR] {exc}")


def page_needs_manual_verify(page) -> bool:
    try:
        body_text = page.locator("body").inner_text(timeout=3000).lower()
    except Exception:
        return False
    return any(k in body_text for k in VERIFY_KEYWORDS)


def find_and_click_next(page, template_gray) -> tuple[bool, float]:
    shot_bytes = page.screenshot(full_page=False)
    arr = np.frombuffer(shot_bytes, dtype=np.uint8)
    screen_gray = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if screen_gray is None:
        return False, 0.0

    best_val = -1.0
    best_loc = None
    best_size = None

    for scale in np.linspace(0.35, 1.6, 26):
        tw = int(template_gray.shape[1] * scale)
        th = int(template_gray.shape[0] * scale)
        if tw < 16 or th < 10 or tw >= screen_gray.shape[1] or th >= screen_gray.shape[0]:
            continue
        resized = cv2.resize(template_gray, (tw, th), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(screen_gray, resized, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if max_val > best_val:
            best_val = float(max_val)
            best_loc = max_loc
            best_size = (tw, th)

    if best_loc is None or best_val < MATCH_THRESHOLD:
        page.screenshot(path="debug_screen.png", full_page=False)
        return False, best_val

    cx = best_loc[0] + best_size[0] / 2.0
    cy = best_loc[1] + best_size[1] / 2.0
    page.mouse.click(cx, cy)
    return True, best_val


def resolve_browser_executable() -> str | None:
    candidates = [
        CHROME_BINARY,
        "/usr/bin/google-chrome",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def launch_browser(p):
    common_args = {
        "user_data_dir": "./chrome_data",
        "headless": False,
        "viewport": {"width": 1280, "height": 720},
        "args": [
            "--no-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--window-position=0,0",
            "--window-size=1280,720",
        ],
    }
    exe_path = resolve_browser_executable()
    if exe_path:
        print(f"[BROWSER] Using executable: {exe_path}")
        return p.chromium.launch_persistent_context(executable_path=exe_path, **common_args)
    print("[BROWSER] Using Playwright default Chromium")
    return p.chromium.launch_persistent_context(**common_args)


def main() -> None:
    if MIN_WAIT_SECONDS > MAX_WAIT_SECONDS:
        raise ValueError("MIN_WAIT_SECONDS cannot be greater than MAX_WAIT_SECONDS")

    template_gray = cv2.imread(TEMPLATE_PATH, cv2.IMREAD_GRAYSCALE)
    if template_gray is None:
        raise FileNotFoundError(f"Template image not found: {TEMPLATE_PATH}")

    os.makedirs("./chrome_data", exist_ok=True)
    consecutive_misses = 0

    with sync_playwright() as p:
        context = launch_browser(p)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(COURSE_URL, wait_until="domcontentloaded", timeout=60000)
        send_ntfy("Course Bot Started", f"Opened {COURSE_URL}")

        if MANUAL_LOGIN_WAIT:
            msg = "noVNC (Port 6080) mein login/session complete karein, phir yahan Enter dabayein."
            send_ntfy("Manual Login Needed", msg, priority="high")
            input(msg + "\n")

        for step in range(1, MAX_STEPS + 1):
            wait_sec = random.randint(MIN_WAIT_SECONDS, MAX_WAIT_SECONDS)
            print(f"[Step {step}/{MAX_STEPS}] Waiting {wait_sec // 60}m {wait_sec % 60}s...")
            time.sleep(wait_sec)

            if page_needs_manual_verify(page):
                page.screenshot(path="debug_screen.png", full_page=False)
                msg = f"Step {step}: Verification/camera prompt detected. Port 6080 mein complete karein."
                send_ntfy("Manual Verification Required", msg, priority="urgent")
                print(msg)
                input("Verification ke baad resume karne ke liye Enter dabayein...\n")
                continue

            before_shot = page.screenshot(full_page=False)
            clicked, score = find_and_click_next(page, template_gray)
            print(f"[Step {step}] clicked={clicked}, score={score:.3f}")

            if not clicked:
                consecutive_misses += 1
                if consecutive_misses >= 3:
                    msg = f"NEXT match nahi mila (last score={score:.3f}). debug_screen.png check karein."
                    send_ntfy("Bot Paused - NEXT Not Found", msg, priority="high")
                    print(msg)
                    input("Fix ke baad Enter dabayein (ya Ctrl+C)...\n")
                    consecutive_misses = 0
                continue

            time.sleep(4)
            after_shot = page.screenshot(full_page=False)
            if before_shot == after_shot:
                consecutive_misses += 1
                print("[WARN] Click ke baad screen change nahi hui.")
            else:
                consecutive_misses = 0
                page.screenshot(path="after_next.png", full_page=False)

        send_ntfy("Course Bot Finished", f"Completed {MAX_STEPS} steps.")
        context.close()


if __name__ == "__main__":
    main()
