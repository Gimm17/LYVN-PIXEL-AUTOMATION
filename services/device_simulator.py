"""Generator identitas device Pixel 10 Pro: IMEI Luhn, Android ID, UA jitter,
dan JS override navigator/WebGL/canvas untuk injeksi CDP."""
import random
from dataclasses import dataclass, replace


def _luhn_checksum(digits: list[int]) -> int:
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10


def _random_imei() -> str:
    # TAC diawali 35 (Pixel) + serial acak + check digit Luhn
    base = [3, 5] + [random.randint(0, 9) for _ in range(12)]
    check = (10 - _luhn_checksum(base)) % 10
    return "".join(map(str, base)) + str(check)


def _android_id() -> str:
    return "".join(random.choices("0123456789abcdef", k=16))


def _chrome_patch(chrome_major: int) -> str:
    return f"{chrome_major}.0.{random.randint(6778, 7200)}.{random.randint(20, 120)}"


def _user_agent(chrome_major: int) -> str:
    return (
        f"Mozilla/5.0 (Linux; Android 16; Pixel 10 Pro) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{_chrome_patch(chrome_major)} "
        "Mobile Safari/537.36"
    )


@dataclass
class DeviceProfile:
    model: str
    imei: str
    android_id: str
    user_agent: str
    build_id: str
    chrome_major: int
    screen_width: int = 390
    screen_height: int = 844
    pixel_ratio: float = 3.0
    locale: str = "en-US"
    timezone: str = "Asia/Jakarta"

    def navigator_overrides_js(self) -> str:
        return f"""
        delete navigator.webdriver;
        Object.defineProperty(navigator, 'webdriver', {{get: () => undefined}});
        Object.defineProperty(navigator, 'platform', {{get: () => 'Linux armv81'}});
        Object.defineProperty(navigator, 'vendor', {{get: () => ''}});
        Object.defineProperty(navigator, 'maxTouchPoints', {{get: () => 5}});
        Object.defineProperty(navigator, 'hardwareConcurrency', {{get: () => 9}});
        Object.defineProperty(navigator, 'deviceMemory', {{get: () => 16}});
        Object.defineProperty(navigator, 'userAgentData', {{
            get: () => ({{
                mobile: true,
                brands: [
                    {{brand: 'Not A;Brand', version: '99'}},
                    {{brand: 'Chromium', version: '{self.chrome_major}'}},
                    {{brand: 'Google Chrome', version: '{self.chrome_major}'}},
                ],
                getHighEntropyValues: async (hints) => ({{
                    platform: 'Android',
                    platformVersion: '16.0.0',
                    architecture: 'arm',
                    model: '{self.model}',
                    mobile: true,
                }}),
            }})
        }});
        const getParameter = WebGLRenderingContext.prototype.getParameter;
        WebGLRenderingContext.prototype.getParameter = function(param) {{
            if (param === 37445) return 'Qualcomm';
            if (param === 37446) return 'Adreno (TM) 750';
            return getParameter.apply(this, [param]);
        }};
        const origToDataURL = HTMLCanvasElement.prototype.toDataURL;
        HTMLCanvasElement.prototype.toDataURL = function(...args) {{
            const ctx = this.getContext('2d');
            if (ctx) {{
                const style = ctx.fillStyle; ctx.fillStyle = 'rgba(0,0,0,0.01)';
                ctx.fillRect(Math.floor(Math.random()*2), 0, 1, 1); ctx.fillStyle = style;
            }}
            return origToDataURL.apply(this, args);
        }};
        """

    def with_chrome_major(self, chrome_major: int) -> "DeviceProfile":
        """Return this identity with UA fields aligned to a browser major."""
        return replace(
            self,
            chrome_major=chrome_major,
            user_agent=_user_agent(chrome_major),
        )


def create_device_profile(chrome_major: int | None = None) -> DeviceProfile:
    if chrome_major is None:
        chrome_major = random.randint(138, 141)
    if isinstance(chrome_major, bool) or not isinstance(chrome_major, int) or chrome_major <= 0:
        raise ValueError("chrome_major must be a positive integer")
    build = f"BQ3A.{random.randint(240100, 250900)}.000"
    return DeviceProfile(
        model="Pixel 10 Pro",
        imei=_random_imei(),
        android_id=_android_id(),
        user_agent=_user_agent(chrome_major),
        build_id=build,
        chrome_major=chrome_major,
    )
