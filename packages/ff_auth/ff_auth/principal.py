"""Token se nikla user: kaun hai aur kya roles hain."""
import hashlib
import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class RoleGrant:
    role: str
    scope: str


@dataclass(frozen=True)
class UserPrincipal:
    user_id: uuid.UUID
    email: str
    department: str | None
    roles: tuple[RoleGrant, ...]
    token: str  # asli token: Chat isi se Knowledge ko call karegi (design: user ka apna token)

    @property
    def role_keys(self) -> frozenset[str]:
        return frozenset(r.role for r in self.roles)

    def has_any_role(self, *keys: str) -> bool:
        return bool(self.role_keys & set(keys))


def scope_hash(principal: UserPrincipal) -> str:
    """Design: sorted role keys (scope ke saath) ka SHA-256, pehle 16 akshar.
    Department nahi. Same roles = same hash = same cache group."""
    parts = sorted(f"{r.role}:{r.scope}" for r in principal.roles)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]
