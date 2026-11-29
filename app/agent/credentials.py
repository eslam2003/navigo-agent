"""Pluggable ways of establishing a logged-in browser session for a user on a site.

The booking flow only needs "a valid session exists"; HOW it is obtained is the provider's job:

- ChatCredentialProvider (testing only, mock_site only): asks username, then password, in chat;
  uses them once for the login call; the password is never stored, logged, or kept in state.
- InteractiveLoginProvider (future, for real sites): opens a headed browser so the user logs in
  themselves, then saves only the encrypted storage_state. No password passes through us.

Providers are step machines so the chat layer can drive them message by message.
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal

from app.adapters.base import AuthError, LoginStatus, NeedsUserInput, SiteAdapter

log = logging.getLogger(__name__)

Field = Literal["username", "password", "otp", "captcha", "interactive_done"]


class ProviderNotAllowed(Exception):
    pass


@dataclass
class LoginStep:
    kind: Literal["ask", "done", "failed"]
    field: Field | None = None
    sensitive: bool = False  # the user's answer must be deleted from the chat
    error: str | None = None  # "bad_credentials" | "wrong_otp" | "captcha" | "too_many_attempts"
    photo: bytes | None = None


@dataclass
class LoginContext:
    user_id: int
    site: str
    adapter: SiteAdapter
    awaiting: Field | None = None
    username: str | None = None
    captcha_answer: str | None = None
    attempts: dict[str, int] = field(default_factory=dict)

    def bump(self, key: str) -> int:
        self.attempts[key] = self.attempts.get(key, 0) + 1
        return self.attempts[key]


class CredentialProvider(ABC):
    name: str
    allowed_sites: frozenset[str] | None = None  # None = any approved site

    def check_allowed(self, site: str) -> None:
        if self.allowed_sites is not None and site not in self.allowed_sites:
            raise ProviderNotAllowed(f"{self.name} is not allowed for site {site!r}")

    @abstractmethod
    async def start(self, ctx: LoginContext) -> LoginStep: ...

    @abstractmethod
    async def submit(self, ctx: LoginContext, value: str) -> LoginStep: ...


MAX_ATTEMPTS = 3


class ChatCredentialProvider(CredentialProvider):
    """TESTING ONLY. Enforced in code: mock_site only."""

    name = "chat"
    allowed_sites = frozenset({"mock"})

    async def start(self, ctx: LoginContext) -> LoginStep:
        self.check_allowed(ctx.site)
        return self._ask(ctx, "username")

    def _ask(self, ctx: LoginContext, f: Field, **kw) -> LoginStep:
        ctx.awaiting = f
        return LoginStep("ask", f, sensitive=(f == "password"), **kw)

    async def submit(self, ctx: LoginContext, value: str) -> LoginStep:
        self.check_allowed(ctx.site)
        match ctx.awaiting:
            case "username":
                ctx.username = value.strip()
                return self._ask(ctx, "password")
            case "password":
                # `value` is the password: used for this one call and never stored.
                return await self._login(ctx, value)
            case "captcha":
                ctx.captcha_answer = value.strip()
                # the password was not kept, so ask for it again for the retry
                return self._ask(ctx, "password")
            case "otp":
                try:
                    await ctx.adapter.submit_otp(value.strip())
                except AuthError:
                    if ctx.bump("otp") >= MAX_ATTEMPTS:
                        return LoginStep("failed", error="too_many_attempts")
                    return self._ask(ctx, "otp", error="wrong_otp")
                ctx.awaiting = None
                return LoginStep("done")
        return LoginStep("failed", error="unexpected_input")

    async def _login(self, ctx: LoginContext, password: str) -> LoginStep:
        captcha, ctx.captcha_answer = ctx.captcha_answer, None
        try:
            status = await ctx.adapter.login(ctx.username or "", password, captcha_answer=captcha)
        except NeedsUserInput as e:
            if e.kind == "captcha":
                return self._ask(ctx, "captcha", error="captcha", photo=e.screenshot)
            raise
        except AuthError:
            if ctx.bump("login") >= MAX_ATTEMPTS:
                return LoginStep("failed", error="too_many_attempts")
            return self._ask(ctx, "username", error="bad_credentials")
        if status is LoginStatus.OTP_REQUIRED:
            return self._ask(ctx, "otp")
        ctx.awaiting = None
        return LoginStep("done")


class InteractiveLoginProvider(CredentialProvider):
    """For real sites (future). The user logs in themselves in a headed browser window.

    TODO(phase: real-site onboarding, needs owner approval per site):
      1. Launch a HEADED Chromium (Playwright) on the approved site's login page, on a machine the
         user controls (or a remote browser streamed to them).
      2. Tell the user in Telegram to log in there (including OTP/CAPTCHA) and press "خلصت".
      3. On "done", verify with adapter.check_session(), then export storage_state and save it
         ONLY via SessionStore (Fernet-encrypted). Never read form fields or intercept requests.
      4. Close the headed browser. Later runs reuse the encrypted session headlessly.
    """

    name = "interactive"
    allowed_sites = None

    async def start(self, ctx: LoginContext) -> LoginStep:
        raise NotImplementedError("InteractiveLoginProvider is a stub; see TODO in docstring")

    async def submit(self, ctx: LoginContext, value: str) -> LoginStep:
        raise NotImplementedError("InteractiveLoginProvider is a stub; see TODO in docstring")


def provider_for(site: str) -> CredentialProvider:
    if site in ChatCredentialProvider.allowed_sites:
        return ChatCredentialProvider()
    return InteractiveLoginProvider()
