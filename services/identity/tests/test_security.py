from app.core.security import passwords


def test_hash_is_not_the_password():
    password_hash = passwords.hash("correct horse battery")
    assert "correct horse" not in password_hash
    assert password_hash.startswith("$argon2id$")


def test_same_password_gives_different_hashes():
    # Different random salt each time.
    assert passwords.hash("same-password-123") != passwords.hash("same-password-123")


def test_correct_password_verifies():
    password_hash = passwords.hash("correct horse battery")
    assert passwords.verify(password_hash, "correct horse battery") is True


def test_wrong_password_fails():
    password_hash = passwords.hash("correct horse battery")
    assert passwords.verify(password_hash, "wrong horse battery") is False


def test_garbage_hash_fails_safely():
    assert passwords.verify("this-is-not-a-hash", "anything") is False


def test_dummy_verify_runs_without_error():
    passwords.dummy_verify()