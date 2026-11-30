def bare_mail_id(mail_id: str | None) -> str:
    return (mail_id or "").strip().strip("<>").strip()


def same_mail_id(stored: str | None, given: str | None) -> bool:
    wanted = bare_mail_id(given)
    return bool(wanted) and bare_mail_id(stored) == wanted
