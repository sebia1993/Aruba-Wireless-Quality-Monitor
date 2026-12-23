"""S15 evidence: real visible Windows browser DPI, never alter display settings.

Native coverage is only the actual runner's measured scale. Run explicitly on
already configured 100/125/150% interactive desktops to complete the matrix.
Separate CSS/device scale emulation is not native evidence.
"""
import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import time


class NativeMeasurementUnavailable(RuntimeError):
    """The current hosted desktop cannot supply a visible native DPI proof."""


def measure_window(title):
    user = ctypes.WinDLL("user32", use_last_error=True)
    visitor = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.EnumWindows.argtypes = (visitor, wintypes.LPARAM)
    user.GetDpiForWindow.argtypes = (wintypes.HWND,)
    user.GetDpiForWindow.restype = wintypes.UINT
    user.GetWindowDpiAwarenessContext.argtypes = (wintypes.HWND,)
    user.GetWindowDpiAwarenessContext.restype = wintypes.HANDLE
    user.GetAwarenessFromDpiAwarenessContext.argtypes = (wintypes.HANDLE,)
    user.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
    found = []

    @visitor
    def visit(hwnd, _):
        buf = ctypes.create_unicode_buffer(1024)
        user.GetWindowTextW(hwnd, buf, len(buf))
        if user.IsWindowVisible(hwnd) and title in buf.value:
            found.append(hwnd)
        return True

    for _ in range(40):
        found.clear()
        user.EnumWindows(visit, 0)
        if found:
            break
        time.sleep(.1)
    if len(found) != 1:
        raise NativeMeasurementUnavailable("exact visible synthetic browser HWND not found")
    hwnd = found[0]
    dpi = user.GetDpiForWindow(hwnd)
    awareness = user.GetAwarenessFromDpiAwarenessContext(
        user.GetWindowDpiAwarenessContext(hwnd))
    if dpi <= 0 or awareness != 2:
        raise NativeMeasurementUnavailable("browser HWND lacks measured per-monitor DPI awareness")
    return dpi


def check_scale(dpi, dpr, expected):
    if abs(dpr-dpi/96) > .02:
        raise AssertionError("browser DPR does not match measured native HWND DPI")
    if expected is not None and dpi != expected:
        raise AssertionError(f"actual native DPI {dpi}, required {expected}")


def run(output, channels, expected=None, *, emulate_only=False, executable=None):
    from playwright.sync_api import sync_playwright
    from tools.browser_device_validation import server
    from tools.settings_narrow_input_browser import exercise

    output.mkdir(parents=True, exist_ok=True)
    receipt = {"native": [], "native_unavailable": [], "css_emulation": [], "native_required_dpi": [96,120,144],
               "native_complete": False, "physical_touch_verified": False}
    try:
        with TemporaryDirectory() as tmp, sync_playwright() as pw:
            with server(Path(tmp).resolve()) as (base, token, devices):
                devices.dispatch({"action":"configure","username":"fixture","password":"fixture-only",
                                  "remember":False,"hosts":["192.0.2.10"]})
                for channel in channels:
                    options = {"executable_path":executable} if executable else {"channel":channel}
                    if not emulate_only:
                        if sys.platform != "win32":
                            raise RuntimeError("native Windows evidence requires Windows")
                        try:
                            with pw.chromium.launch(headless=False, **options) as browser:
                                context = browser.new_context(no_viewport=True)
                                try:
                                    page = context.new_page()
                                    page.goto(base+"#settings="+token)
                                    title = "AWQM-S15-"+secrets.token_hex(8)
                                    page.evaluate("(t)=>document.title=t", title)
                                    page.bring_to_front()
                                    dpi = measure_window(title)
                                    metrics = page.evaluate("""()=>({width:innerWidth,height:innerHeight,
                                        dpr:devicePixelRatio,screenWidth:screen.width,screenHeight:screen.height})""")
                                    check_scale(dpi, metrics["dpr"], expected)
                                    exercise(page,touch=False)
                                    page.screenshot(path=str(output/f"{channel}-native-{dpi}.png"))
                                    # Recheck that the test did not simulate or silently change native DPI.
                                    check_scale(measure_window(title),page.evaluate("devicePixelRatio"),dpi)
                                    receipt["native"].append({"channel":channel,"dpi":dpi,**metrics,
                                                              "keyboard":"passed","native_touch":"not_tested"})
                                finally:
                                    context.close()
                        except NativeMeasurementUnavailable as exc:
                            receipt["native_unavailable"].append({"channel":channel,"reason":str(exc)})
                            if expected is not None:
                                raise
                    with pw.chromium.launch(**options) as browser:
                        for width,height,dpr,touch in ((390,844,1,True),(980,768,1.25,False),
                                                       (1366,768,1.5,False),(1920,1080,1,False)):
                            page = browser.new_page(viewport={"width":width,"height":height},
                                                    device_scale_factor=dpr,has_touch=touch)
                            page.goto(base+"#settings="+token)
                            exercise(page,touch=touch)
                            page.screenshot(path=str(output/f"{channel}-css-{width}.png"))
                            receipt["css_emulation"].append({"channel":channel,"width":width,
                                "height":height,"dpr":dpr,"input":"emulated_touch" if touch else "keyboard"})
                            page.close()
                assert not devices.monitor.requests
        receipt["native_complete"] = all(
            {row["dpi"] for row in receipt["native"] if row["channel"]==channel} >= {96,120,144}
            for channel in channels)
        return receipt
    finally:
        receipt["native_missing_dpi_by_channel"] = {
            channel: sorted({96,120,144}-{row["dpi"] for row in receipt["native"]
                                          if row["channel"]==channel}) for channel in channels}
        (output/"s15-result.json").write_text(json.dumps(receipt,indent=2)+"\n",encoding="utf-8")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--channels",nargs="+",default=["chrome","msedge"])
    parser.add_argument("--expect-dpi",type=int,choices=(96,120,144))
    parser.add_argument("--emulate-only",action="store_true")
    parser.add_argument("--executable")
    args=parser.parse_args()
    if args.emulate_only and args.expect_dpi is not None:
        parser.error("--expect-dpi requires native measurement")
    if args.executable and not args.emulate_only:
        parser.error("--executable is for local emulation only; use real installed channels for native")
    result=run(args.output,args.channels,args.expect_dpi,
               emulate_only=args.emulate_only,executable=args.executable)
    print(json.dumps(result))
