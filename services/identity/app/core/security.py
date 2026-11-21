from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError


class PasswordService:
    def __init__(self) -> None:
        self._hasher = PasswordHasher()  # argon2id with safe defaults
        # A real hash we can check against when the email does not exist.
        self._dummy_hash = self._hasher.hash("dummy-password-for-timing")

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, password_hash: str) -> bool:
        """True if the hash was made with older, weaker settings."""
        return self._hasher.check_needs_rehash(password_hash)

    def dummy_verify(self) -> None:
        """Do the same slow work as a real check, so timing reveals nothing."""
        self.verify(self._dummy_hash, "wrong-password")


passwords = PasswordService()