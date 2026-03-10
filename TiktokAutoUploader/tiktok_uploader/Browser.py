from .cookies import load_cookies_from_file, save_cookies_to_file
from fake_useragent import FakeUserAgentError, UserAgent
from selenium import webdriver
import certifi
import os
import ssl
import threading
import undetected_chromedriver as uc


WITH_PROXIES = False
CA_BUNDLE = certifi.where()
os.environ.setdefault("SSL_CERT_FILE", CA_BUNDLE)
os.environ.setdefault("REQUESTS_CA_BUNDLE", CA_BUNDLE)
os.environ.setdefault("CURL_CA_BUNDLE", CA_BUNDLE)
ssl._create_default_https_context = lambda *args, **kwargs: ssl.create_default_context(cafile=CA_BUNDLE)


class Browser:
    __instance = None
    __instance_lock = threading.Lock()

    @staticmethod
    def get():
        if Browser.__instance is None:
            with Browser.__instance_lock:
                if Browser.__instance is None:
                    Browser.__instance = Browser()
        return Browser.__instance

    @staticmethod
    def reset():
        instance = Browser.__instance
        if instance is None:
            return
        try:
            instance._driver.quit()
        except Exception:
            pass
        Browser.__instance = None

    def __init__(self):
        if Browser.__instance is not None:
            raise Exception("This class is a singleton!")
        Browser.__instance = self
        self.user_agent = ""
        self._driver = self._build_driver()
        self.with_random_user_agent()

    def _build_driver(self):
        try:
            return self._build_undetected_driver()
        except Exception as exc:
            print(f"[warning] undetected_chromedriver falhou, usando selenium padrão: {exc}")
            return self._build_selenium_driver()

    def _build_undetected_driver(self):
        options = uc.ChromeOptions()
        options.add_argument("--no-first-run")
        options.add_argument("--no-default-browser-check")
        return uc.Chrome(options=options)

    def _build_selenium_driver(self):
        options = webdriver.ChromeOptions()
        options.add_argument("--no-first-run")
        options.add_argument("--no-default-browser-check")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        driver = webdriver.Chrome(options=options)
        try:
            driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {
                    "source": """
                        Object.defineProperty(navigator, 'webdriver', {
                            get: () => undefined
                        });
                    """,
                },
            )
        except Exception:
            pass
        return driver

    def with_random_user_agent(self, fallback=None):
        """Set random user agent.
        NOTE: This could fail with `FakeUserAgentError`.
        Provide `fallback` str to set the user agent to the provided string, in case it fails.
        If fallback is not provided the exception is re-raised"""

        try:
            self.user_agent = UserAgent().random
        except FakeUserAgentError as e:
            if fallback:
                self.user_agent = fallback
            else:
                raise e

    @property
    def driver(self):
        return self._driver

    def load_cookies_from_file(self, filename):
        cookies = load_cookies_from_file(filename)
        for cookie in cookies:
            self._driver.add_cookie(cookie)
        self._driver.refresh()

    def save_cookies(self, filename: str, cookies: list = None):
        save_cookies_to_file(cookies, filename)


if __name__ == "__main__":
    import os
    # get current relative path of this file.
    print(os.path.dirname(os.path.abspath(__file__)))
