"""Who a VCS account is in Diffplane, and their role now.

Used to count approvals given outside Diffplane (plugins.gitlab_cicd.mr_approvals):
an approval of a GitLab merge request counts as the decision of the Diffplane user
behind the GitLab account, and only if that user may approve (editor or admin).

Three ways to find the user, in this order:

1. **A VCS identity** an admin made (Settings & Compliance > GitLab Users, core.models.VcsIdentity):
   the GitLab account is linked to that Diffplane user by name.
2. **The GitLab username on the Keycloak user**: an attribute (KEYCLOAK_GITLAB_USERNAME_ATTRIBUTE,
   default `gitlab_username`; `github_username` for GitHub) filled in when the account is
   created. Used only while Keycloak's user profile declares the attribute and users
   cannot edit it, so nobody can claim someone else's account. When GitLab shows the
   account's email, it must be the Keycloak user's email too.
3. **The work email**: people sign in to GitLab and to Diffplane with their work
   account; the GitLab user's email is looked up among Keycloak's users (exactly one,
   enabled, email verified).

2 and 3 need a Keycloak service account (KEYCLOAK_DIRECTORY_CLIENT_ID/SECRET) allowed
to read users.

A GitLab account is never matched to a Diffplane user by name alone: anyone can
register a GitLab.com username, so a same-named account says nothing about who it is.
(For authors, services.approvals.change_authors does match by name, because there
a false match only stops someone from approving.)

The role is read when the approval is imported, not remembered from a login: from
BASIC_AUTH_USERS for local users, from Keycloak's role mappings (realm roles and the
Diffplane client's roles, as in core.security.verify_keycloak_token) for Keycloak users.
A user whose role cannot be read is not matched.
"""

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import httpx

from core.settings import settings

logger = logging.getLogger(__name__)

# Keycloak answers are cached this long within one process: a sync asks about the
# same few approvers every round.
CACHE_SECONDS = 300


@dataclass(frozen=True)
class DirectoryUser:
    username: str
    role: str
    via: str          # "vcs-identity" or "keycloak-email"
    email: Optional[str] = None


class NotFound(Exception):
    """No Diffplane user for the account; the message says why (for the audit log)."""


def role_from_names(names) -> str:
    """Diffplane's role from Keycloak role names, as core.security.verify_keycloak_token."""
    normalized = {str(r).lower() for r in names}
    if "admin" in normalized:
        return "admin"
    if "editor" in normalized:
        return "editor"
    return "viewer"


def username_from_keycloak_user(user: Dict[str, Any], claim: str) -> Optional[str]:
    """The name Diffplane knows a Keycloak user by: the value of KEYCLOAK_USERNAME_CLAIM
    their tokens carry (core.security)."""
    if claim == "preferred_username":
        return user.get("username")
    if claim == "email":
        return user.get("email")
    if claim == "sub":
        return user.get("id")
    values = (user.get("attributes") or {}).get(claim) or []
    return values[0] if values else None


class KeycloakDirectory:
    """Keycloak's admin API, read with a service account (client credentials)."""

    def __init__(self, base_url: str, realm: str, client_id: str, client_secret: str,
                 diffplane_client_id: str, username_claim: str,
                 vcs_attributes: Optional[Dict[str, str]] = None):
        self.base = base_url.rstrip("/")
        self.realm = realm
        self.client_id = client_id
        self.client_secret = client_secret
        self.diffplane_client_id = diffplane_client_id
        self.username_claim = username_claim
        # platform -> the user attribute holding the person's username there
        self.vcs_attributes = {k: v for k, v in (vcs_attributes or {}).items() if v}
        self._token: Optional[Tuple[str, float]] = None
        self._client_uuid: Optional[str] = None
        self._cache: Dict[Tuple[str, str], Tuple[Any, float]] = {}

    @classmethod
    def from_settings(cls) -> Optional["KeycloakDirectory"]:
        if settings.auth_mode not in ("keycloak", "hybrid"):
            return None
        if not (settings.keycloak_directory_client_id and settings.keycloak_directory_client_secret):
            return None
        return cls(settings.keycloak_url, settings.keycloak_realm, settings.keycloak_directory_client_id,
                   settings.keycloak_directory_client_secret, settings.keycloak_client_id,
                   settings.keycloak_username_claim or "preferred_username",
                   {"gitlab": settings.keycloak_gitlab_username_attribute,
                    "github": settings.keycloak_github_username_attribute})

    async def _access_token(self, http: httpx.AsyncClient) -> str:
        now = time.monotonic()
        if self._token and self._token[1] > now:
            return self._token[0]
        r = await http.post(f"{self.base}/realms/{self.realm}/protocol/openid-connect/token",
                            data={"grant_type": "client_credentials", "client_id": self.client_id,
                                  "client_secret": self.client_secret}, timeout=15.0)
        r.raise_for_status()
        body = r.json()
        # Renewed a little before it expires.
        self._token = (body["access_token"], now + max(10, int(body.get("expires_in", 60)) - 10))
        return self._token[0]

    async def _get(self, http: httpx.AsyncClient, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        token = await self._access_token(http)
        r = await http.get(f"{self.base}/admin/realms/{self.realm}{path}", params=params or {},
                           headers={"Authorization": f"Bearer {token}"}, timeout=15.0)
        r.raise_for_status()
        return r.json()

    async def _role(self, http: httpx.AsyncClient, user_id: str) -> str:
        names = [r.get("name") for r in await self._get(http, f"/users/{user_id}/role-mappings/realm/composite")]
        if self._client_uuid is None:
            clients = await self._get(http, "/clients", {"clientId": self.diffplane_client_id})
            self._client_uuid = clients[0]["id"] if clients else ""
        if self._client_uuid:
            names += [r.get("name") for r in await self._get(
                http, f"/users/{user_id}/role-mappings/clients/{self._client_uuid}/composite")]
        return role_from_names(names)

    async def _cached(self, key: Tuple[str, str], compute):
        hit = self._cache.get(key)
        now = time.monotonic()
        if hit and now - hit[1] < CACHE_SECONDS:
            if isinstance(hit[0], NotFound):
                raise hit[0]
            return hit[0]
        try:
            value = await compute()
        except NotFound as e:
            self._cache[key] = (e, now)
            raise
        self._cache[key] = (value, now)
        return value

    async def by_email(self, email: str) -> DirectoryUser:
        """The Keycloak user with this (verified) email, and their role."""
        async def compute():
            async with httpx.AsyncClient() as http:
                found = [u for u in await self._get(http, "/users", {"email": email, "exact": "true"})
                         if (u.get("email") or "").lower() == email.lower()]
                if not found:
                    raise NotFound(f"no Keycloak user has the email {email}")
                if len(found) > 1:
                    raise NotFound(f"{len(found)} Keycloak users have the email {email}")
                user = found[0]
                if not user.get("enabled", False):
                    raise NotFound(f"the Keycloak user with the email {email} is disabled")
                if not user.get("emailVerified", False):
                    raise NotFound(f"the Keycloak user's email {email} is not verified")
                username = username_from_keycloak_user(user, self.username_claim)
                if not username:
                    raise NotFound(f"the Keycloak user with the email {email} has no {self.username_claim}")
                return DirectoryUser(username=username, role=await self._role(http, user["id"]),
                                     via="keycloak-email", email=email)
        return await self._cached(("email", email.lower()), compute)

    async def _attribute_is_admin_only(self, http: httpx.AsyncClient, attribute: str) -> Optional[str]:
        """None if users cannot set `attribute` on themselves; else why it cannot be trusted.

        Keycloak's user profile says who may edit each declared attribute. An attribute
        it does not declare is not trusted: depending on the version and settings, users
        may be able to set undeclared attributes through the account console or API.
        """
        try:
            profile = await self._get(http, "/users/profile")
        except httpx.HTTPStatusError as e:
            return f"Keycloak's user profile could not be read ({e.response.status_code})"
        for attr in profile.get("attributes") or []:
            if attr.get("name") == attribute:
                editors = (attr.get("permissions") or {}).get("edit") or []
                if "user" in editors:
                    return f"users can edit the {attribute} attribute themselves (user profile)"
                return None
        return f"Keycloak's user profile does not declare the {attribute} attribute"

    async def by_vcs_username(self, platform: str, external_username: str, emails: List[str]) -> DirectoryUser:
        """The Keycloak user whose `<platform>_username` attribute is this account."""
        attribute = self.vcs_attributes.get(platform)
        if not attribute:
            raise NotFound(f"no Keycloak attribute is configured for {platform} usernames")

        async def compute():
            async with httpx.AsyncClient() as http:
                distrust = await self._attribute_is_admin_only(http, attribute)
                if distrust:
                    raise NotFound(distrust)
                wanted = external_username.lower()
                found = [u for u in await self._get(http, "/users", {"q": f"{attribute}:{external_username}"})
                         if wanted in {(v or "").lower() for v in (u.get("attributes") or {}).get(attribute) or []}]
                if not found:
                    raise NotFound(f"no Keycloak user has {attribute} {external_username}")
                if len(found) > 1:
                    raise NotFound(f"{len(found)} Keycloak users have {attribute} {external_username}")
                user = found[0]
                if not user.get("enabled", False):
                    raise NotFound(f"the Keycloak user with {attribute} {external_username} is disabled")
                username = username_from_keycloak_user(user, self.username_claim)
                if not username:
                    raise NotFound(f"the Keycloak user with {attribute} {external_username} has no "
                                   f"{self.username_claim}")
                return DirectoryUser(username=username, role=await self._role(http, user["id"]),
                                     via=f"keycloak-{attribute}", email=user.get("email"))

        user = await self._cached(("vcs", f"{platform}:{external_username.lower()}"), compute)
        # A second check where GitLab shows the account's email: the attribute names an
        # account the person had when it was set; GitLab usernames can be renamed and
        # taken by someone else.
        shown = {e.lower() for e in emails if e}
        if shown and user.email and user.email.lower() not in shown:
            raise NotFound(f"{platform} user {external_username} has another email than the Keycloak user "
                           f"{user.username} whose {attribute} names them")
        return user

    async def role_of(self, username: str) -> str:
        """The current role of the Keycloak user Diffplane knows as `username`."""
        async def compute():
            async with httpx.AsyncClient() as http:
                if self.username_claim == "preferred_username":
                    users = await self._get(http, "/users", {"username": username, "exact": "true"})
                elif self.username_claim == "email":
                    users = await self._get(http, "/users", {"email": username, "exact": "true"})
                elif self.username_claim == "sub":
                    users = [await self._get(http, f"/users/{username}")]
                else:
                    users = await self._get(http, "/users", {"q": f"{self.username_claim}:{username}"})
                users = [u for u in users if username_from_keycloak_user(u, self.username_claim) == username]
                if len(users) != 1:
                    raise NotFound(f"Keycloak has {len(users)} users named {username}")
                if not users[0].get("enabled", False):
                    raise NotFound(f"the Keycloak user {username} is disabled")
                return await self._role(http, users[0]["id"])
        return await self._cached(("role", username), compute)


def _basic_users() -> Dict[str, Any]:
    if settings.auth_mode not in ("basic", "hybrid"):
        return {}
    from core.security import parse_basic_users
    return parse_basic_users(settings.basic_auth_users)


class UserDirectory:
    """Finds the Diffplane user behind a VCS account (see the module docstring)."""

    def __init__(self, db, keycloak: Optional[KeycloakDirectory] = None, basic_users=None):
        self.db = db
        self.keycloak = keycloak
        self.basic_users = basic_users if basic_users is not None else _basic_users()

    @classmethod
    def from_settings(cls, db) -> "UserDirectory":
        return cls(db, KeycloakDirectory.from_settings())

    @property
    def can_match_email(self) -> bool:
        return self.keycloak is not None

    async def role_of(self, username: str) -> str:
        if username in self.basic_users:
            return self.basic_users[username].role
        if self.keycloak is not None:
            return await self.keycloak.role_of(username)
        raise NotFound(f"Diffplane cannot read the role of {username}: not a local user, "
                       "and no Keycloak service account is configured")

    def linked_username(self, platform: str, external_username: str) -> Optional[str]:
        from core.models import VcsIdentity
        row = self.db.query(VcsIdentity).filter(VcsIdentity.platform == platform,
                                                VcsIdentity.external_username == external_username).first()
        return row.diffplane_username if row else None

    async def find(self, platform: str, external_username: str, emails: List[str]) -> DirectoryUser:
        """The Diffplane user behind a VCS account; NotFound says why there is none."""
        linked = self.linked_username(platform, external_username)
        if linked:
            return DirectoryUser(username=linked, role=await self.role_of(linked), via="vcs-identity")
        if self.keycloak is None:
            raise NotFound(f"{platform} user {external_username} is not linked to a Diffplane user "
                           "(Settings & Compliance > GitLab Users), and without a Keycloak service account "
                           "Diffplane cannot match work emails")
        emails = [e for e in dict.fromkeys(e.strip() for e in emails if e and e.strip())]
        reasons = []
        try:
            user = await self.keycloak.by_vcs_username(platform, external_username, emails)
            if user.username in self.basic_users:
                reasons.append(f"the Keycloak user {user.username} has the name of a local user")
            else:
                return user
        except NotFound as e:
            reasons.append(str(e))
        if not emails:
            raise NotFound("; ".join(reasons + [
                f"{platform} does not show an email for {external_username} (use an admin token, or have "
                "them set a public email)"]))
        for email in emails:
            try:
                user = await self.keycloak.by_email(email)
            except NotFound as e:
                reasons.append(str(e))
                continue
            # As at login (core.security): in hybrid mode a Keycloak account may not
            # take the name of a local user.
            if user.username in self.basic_users:
                reasons.append(f"the Keycloak user {user.username} has the name of a local user")
                continue
            return user
        raise NotFound("; ".join(reasons))
