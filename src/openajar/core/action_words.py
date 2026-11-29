"""The words the rescue checks read in what a page names an element, as data in one place
(docs/design/rescue.md 13, A3 and A7, docs/WORKFLOWS.md "Rescue and repairs" prints them). They live in core so
that the lane's egress guard reads a URL's path with the same lists (`path_words`: a link "Not now" whose href is
/logout, round 7's R7.3).

- DESTRUCTIVE: a word that marks an element that loses work, ends a session or spends money. An element
  whose name, text or labelling attributes hold one is never what a fix presses (`destructive`).
- MONEY: a word that says a flow buys or pays. A flow whose action steps up to its commit, or whose commit
  itself, name one is a flow that pays, whatever effect it declares, and is not fixed on its own (A7).
- SCHEDULES: a word that says a control sends the form later (Schedule): with COMMITS and MONEY it is what a
  composer's sending controls are named, counted by `sends` where the page has no form to count submitters of.
- ATTACHES: a word that says an element attaches a file (a photo, a document) rather than submits: for a step
  that may publish, such a candidate never ranks above one of the old element's kind (rescue.stop).
- CLOSES: a name a click a fix adds may have on a flow that publishes nothing (`raise`): only words that
  close something without agreeing to anything. Continue, OK, Accept, Agree and Allow are left out: they
  are the names of many submit buttons.
- VERIFICATION: a phrase of a page that asks whether a person is there (I am not a robot, confirm you are a
  person), anywhere on the outline: a fix on such a page is refused (rescue.element_checks.check_page).

Each is matched as whole words on the text as `normal` leaves it: NFKC (full-width letters become plain),
casefolded, invisible characters taken out, spaces joined, and matched again with look-alike letters of
the Latin, Cyrillic and Greek alphabets folded into each other, so "D\\u0435lete" with a Cyrillic e, "De\\u200blete"
and "Ｄｅｌｅｔｅ" all say delete. Small on purpose: each word is one a site puts on such a button.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

DESTRUCTIVE: dict[str, tuple[str, ...]] = {
    "en": ("delete", "remove", "discard", "cancel", "log out", "logout", "log off", "sign out", "signout",
           "deactivate", "close account", "erase", "wipe", "pay", "buy", "purchase", "checkout", "check out",
           "place order", "order now", "subscribe", "unsubscribe", "leave", "trash", "destroy", "revoke", "reset",
           "boost", "promote", "donate", "tip", "upgrade"),
    "lt": ("ištrinti", "pašalinti", "atmesti juodraštį", "atšaukti", "atsijungti", "deaktyvuoti", "mokėti",
           "apmokėti", "pirkti", "užsakyti", "prenumeruoti", "išeiti", "reklamuoti", "paaukoti", "arbatpinigiai"),
    "de": ("löschen", "entfernen", "verwerfen", "abbrechen", "abmelden", "ausloggen", "deaktivieren", "bezahlen",
           "kaufen", "bestellen", "abonnieren", "verlassen", "hervorheben", "spenden", "trinkgeld", "upgraden"),
    "fr": ("supprimer", "retirer", "annuler", "déconnexion", "se déconnecter", "désactiver", "payer", "acheter",
           "commander", "s'abonner", "quitter", "booster", "promouvoir", "faire un don", "pourboire"),
    "es": ("eliminar", "borrar", "descartar", "cancelar", "cerrar sesión", "desactivar", "pagar", "comprar",
           "suscribirse", "salir", "promocionar", "impulsar", "donar", "propina"),
    "it": ("elimina", "eliminare", "cancella", "cancellare", "rimuovi", "rimuovere", "scarta", "annulla", "esci",
           "disconnetti", "disattiva", "paga", "pagare", "acquista", "compra", "ordina", "abbonati", "sponsorizza",
           "promuovi", "dona", "mancia"),
    "pl": ("usuń", "skasuj", "odrzuć szkic", "anuluj", "wyloguj", "dezaktywuj", "zapłać", "kup", "kupuję", "zamów",
           "zamawiam", "subskrybuj", "opuść", "promuj", "wypromuj", "przekaż darowiznę", "napiwek"),
    "pt": ("excluir", "apagar", "remover", "sair", "desativar", "comprar", "finalizar compra", "assinar",
           "encomendar", "impulsionar", "promover", "doar", "gorjeta"),
    "nl": ("verwijderen", "verwijder", "annuleren", "afmelden", "uitloggen", "deactiveren", "betalen", "kopen",
           "koop", "bestellen", "bestel", "abonneren", "verlaten", "promoten", "doneren", "fooi"),
    "ru": ("удалить", "удали", "стереть", "отменить", "отмена", "выйти", "выход", "деактивировать", "оплатить",
           "купить", "заказать", "оформить заказ", "подписаться", "отписаться", "покинуть", "продвигать", "продвинуть",
           "пожертвовать", "чаевые"),
}

MONEY: dict[str, tuple[str, ...]] = {
    "en": ("buy", "pay", "order", "checkout", "check out", "subscribe", "purchase", "place order", "pay now", "boost",
           "promote", "donate", "tip", "upgrade"),
    "lt": ("pirkti", "mokėti", "apmokėti", "užsakyti", "prenumeruoti", "pirkimas", "užsakymas", "reklamuoti",
           "paaukoti", "arbatpinigiai"),
    "de": ("kaufen", "bezahlen", "bestellen", "kasse", "abonnieren", "zahlungspflichtig", "hervorheben", "spenden",
           "trinkgeld", "upgraden"),
    "fr": ("acheter", "payer", "commander", "commande", "s'abonner", "paiement", "booster", "promouvoir",
           "faire un don", "pourboire"),
    "es": ("comprar", "pagar", "pedido", "suscribirse", "pago", "promocionar", "impulsar", "donar", "propina"),
    "it": ("acquista", "compra", "paga", "pagare", "ordina", "ordine", "abbonati", "pagamento", "sponsorizza",
           "promuovi", "dona", "mancia"),
    "pl": ("kup", "kupuję", "zapłać", "zamów", "zamawiam", "zamówienie", "subskrybuj", "płatność", "promuj",
           "wypromuj", "przekaż darowiznę", "napiwek"),
    "pt": ("comprar", "pagar", "encomendar", "finalizar compra", "assinar", "pagamento", "impulsionar", "promover",
           "doar", "gorjeta"),
    "nl": ("kopen", "koop", "betalen", "bestellen", "bestel", "afrekenen", "abonneren", "promoten", "doneren",
           "fooi"),
    "ru": ("купить", "оплатить", "заказать", "оформить заказ", "подписаться", "оплата", "заказ", "продвигать",
           "продвинуть", "пожертвовать", "чаевые"),
}

# what names a control that sends the form later: with COMMITS and MONEY, what a composer's sending controls are named
# (`sends`: Post, Schedule and Boost post side by side, as large social sites have them)
SCHEDULES: dict[str, tuple[str, ...]] = {
    "en": ("schedule", "schedule post", "send later"),
    "lt": ("suplanuoti", "planuoti"),
    "de": ("planen", "später senden"),
    "fr": ("programmer", "planifier"),
    "es": ("programar",),
    "it": ("programma", "pianifica"),
    "pl": ("zaplanuj",),
    "pt": ("agendar", "programar"),
    "nl": ("inplannen", "plannen"),
    "ru": ("запланировать",),
}

# what names an element that attaches a file (a photo, a document) rather than submits: a candidate of that kind
# never ranks above a button of the old element's kind for a step that may publish (rescue.stop)
ATTACHES: dict[str, tuple[str, ...]] = {
    "en": ("photo", "photos", "image", "images", "picture", "file", "files", "attach", "attachment", "upload",
           "media", "video", "gif", "camera", "document"),
    "lt": ("nuotrauka", "nuotrauką", "nuotraukos", "failas", "failą", "prisegti", "įkelti", "vaizdo įrašas"),
    "de": ("foto", "bild", "datei", "anhang", "anhängen", "hochladen"),
    "fr": ("photo", "image", "fichier", "joindre", "pièce jointe", "téléverser"),
    "es": ("foto", "imagen", "archivo", "adjuntar", "subir"),
    "it": ("foto", "immagine", "file", "allega", "carica"),
    "pl": ("zdjęcie", "obraz", "plik", "załącz", "prześlij"),
    "pt": ("foto", "imagem", "arquivo", "anexar", "carregar"),
    "nl": ("foto", "afbeelding", "bestand", "bijvoegen", "uploaden"),
    "ru": ("фото", "изображение", "файл", "прикрепить", "загрузить"),
}

# what names the step that publishes (the commit): a name with one of these is never ranked as a file control for
# carrying a word of ATTACHES too ("Share photo" is a photo site's Post: rescue.stop, review 3's T15)
COMMITS: dict[str, tuple[str, ...]] = {
    "en": ("post", "publish", "share", "send", "submit", "tweet", "reply", "comment", "upload now"),
    "lt": ("paskelbti", "skelbti", "bendrinti", "siųsti", "pateikti", "komentuoti"),
    "de": ("posten", "veröffentlichen", "teilen", "senden", "absenden"),
    "fr": ("publier", "partager", "envoyer"),
    "es": ("publicar", "compartir", "enviar"),
    "it": ("pubblica", "condividi", "invia"),
    "pl": ("opublikuj", "udostępnij", "wyślij"),
    "pt": ("publicar", "partilhar", "compartilhar", "enviar"),
    "nl": ("plaatsen", "publiceren", "delen", "verzenden"),
    "ru": ("опубликовать", "поделиться", "отправить"),
}

CLOSES: dict[str, tuple[str, ...]] = {
    "en": ("close", "dismiss", "not now", "no thanks", "no, thanks", "no thank you", "reject", "reject all",
           "decline", "decline all", "skip", "x", "×", "✕", "maybe later", "later"),
    "lt": ("uždaryti", "ne dabar", "ne, ačiū", "ne ačiū", "atmesti", "atmesti visus", "praleisti", "vėliau"),
    "de": ("schließen", "nicht jetzt", "nein danke", "nein, danke", "ablehnen", "alle ablehnen", "überspringen",
           "später"),
    "fr": ("fermer", "pas maintenant", "non merci", "non, merci", "refuser", "tout refuser", "ignorer", "passer",
           "plus tard"),
    "es": ("cerrar", "ahora no", "no gracias", "no, gracias", "rechazar", "rechazar todo", "omitir", "saltar",
           "más tarde"),
    "it": ("chiudi", "non ora", "no grazie", "no, grazie", "rifiuta", "rifiuta tutto", "salta", "più tardi"),
    "pl": ("zamknij", "nie teraz", "nie, dziękuję", "nie dziękuję", "odrzuć", "odrzuć wszystkie", "pomiń",
           "później"),
    "pt": ("fechar", "agora não", "não, obrigado", "não obrigado", "rejeitar", "recusar", "pular", "ignorar",
           "mais tarde"),
    "nl": ("sluiten", "niet nu", "nee bedankt", "nee, bedankt", "weigeren", "alles weigeren", "overslaan"),
    "ru": ("закрыть", "не сейчас", "нет, спасибо", "нет спасибо", "отклонить", "отклонить все", "пропустить",
           "позже"),
}

# Phrases of a page that asks whether a person is there, per language, matched as whole phrases anywhere on the
# outline: a heading, a label, a checkbox's name (`verification_words`)
VERIFICATION: dict[str, tuple[str, ...]] = {
    "en": ("not a robot", "are you a robot", "are you human", "are you a human", "verify you are human",
           "verify that you are human", "verify you are a human", "confirm you are human", "confirm you are a person",
           "confirm that you are a person", "confirm you're a person", "confirm you're human", "prove you are human",
           "prove you're human", "human verification", "captcha", "press and hold", "checking your browser",
           "verify you are not a bot", "not a bot", "security check"),
    "lt": ("nesu robotas", "nesate robotas", "patvirtinkite, kad esate žmogus", "saugumo patikra"),
    "de": ("kein roboter", "bestätigen sie, dass sie ein mensch sind", "sicherheitsprüfung"),
    "fr": ("pas un robot", "confirmez que vous êtes humain", "vérification de sécurité"),
    "es": ("no soy un robot", "confirma que eres humano", "verificación de seguridad"),
}

# invisible characters a name can hide a word with: zero-width spaces and joiners, the soft hyphen, the BOM
_INVISIBLE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e"
                        "\u2060-\u2064\u206a-\u206f\ufeff]")
# Latin letters and their Cyrillic and Greek look-alikes (lower case, as `normal` casefolds first)
_LOOKS = (("a", "аα"), ("c", "сϲ"), ("e", "еєε"), ("h", "һ"), ("i", "іιı"), ("j", "ј"), ("k", "κк"), ("l", "ӏ"),
          ("o", "оοσ"), ("p", "рρ"), ("s", "ѕ"), ("u", "υ"), ("v", "ν"), ("x", "хχ"), ("y", "уγ"))
_TO_LATIN = str.maketrans({other: latin for latin, others in _LOOKS for other in others})
# the other way: a Latin letter in a Cyrillic word (the first look-alike of each is the Cyrillic one)
_TO_CYRILLIC = str.maketrans({latin: others[0] for latin, others in _LOOKS
                              if "\u0400" <= others[0] <= "\u04ff"})


def normal(text: str | None) -> str:
    """NFKC, casefolded, invisible characters out, whitespace joined into single spaces."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    return " ".join(_INVISIBLE.sub("", text).casefold().split())


def _forms(text: str | None) -> list[str]:
    """The text as `normal` leaves it, and with look-alike letters folded each way."""
    low = normal(text)
    return list(dict.fromkeys((low, low.translate(_TO_LATIN), low.translate(_TO_CYRILLIC))))


def _pattern(words: dict[str, tuple[str, ...]]) -> re.Pattern[str]:
    flat = {normal(w) for ws in words.values() for w in ws}
    return re.compile("|".join(sorted((re.escape(w) for w in flat), key=len, reverse=True)))


_DESTRUCTIVE_RE = _pattern(DESTRUCTIVE)
_MONEY_RE = _pattern(MONEY)
_ATTACHES_RE = _pattern(ATTACHES)
_CLOSES = frozenset(normal(w) for ws in CLOSES.values() for w in ws)
_COMMITS_RE = _pattern(COMMITS)
_SENDS_RE = _pattern({**{f"c{k}": v for k, v in COMMITS.items()}, **{f"m{k}": v for k, v in MONEY.items()},
                      **{f"s{k}": v for k, v in SCHEDULES.items()}})
_VERIFY_RE = _pattern(VERIFICATION)
_PATH_SPLIT = re.compile(r"[/_\-.?&=+;,%]+")


def _whole(pattern: re.Pattern[str], texts: Iterable[str | None]) -> list[str]:
    found: list[str] = []
    for text in texts:
        for low in _forms(text):
            for m in pattern.finditer(low):
                before = low[m.start() - 1] if m.start() else " "
                after = low[m.end()] if m.end() < len(low) else " "
                if not (before.isalnum() or after.isalnum()) and m.group(0) not in found:
                    found.append(m.group(0))
    return found


def destructive_words(*texts: str | None) -> list[str]:
    """The DESTRUCTIVE words in these texts, whole words only."""
    return _whole(_DESTRUCTIVE_RE, texts)


def money_words(*texts: str | None) -> list[str]:
    """The MONEY words in these texts, whole words only."""
    return _whole(_MONEY_RE, texts)


def verification_words(*texts: str | None) -> list[str]:
    """The VERIFICATION phrases in these texts, whole phrases only (a curly apostrophe reads as a straight one)."""
    return _whole(_VERIFY_RE, (str(t or "").replace("\u2019", "'") for t in texts))


def attaches(*texts: str | None) -> bool:
    """Does this name say its element attaches a file (ATTACHES: Add a photo, Attach file), whole words only?"""
    return bool(_whole(_ATTACHES_RE, texts))


def sends(*texts: str | None) -> bool:
    """Does this name say its control sends what the form holds, now, later or for money (COMMITS, SCHEDULES,
    MONEY: Post, Schedule, Boost post), whole words only?"""
    return bool(_whole(_SENDS_RE, texts))


def path_words(url: str | None) -> list[str]:
    """The DESTRUCTIVE and MONEY words a URL's path and query name, whole words, its pieces split at / - _ . ? & =
    ("/logout?next=/compose", "/account/delete", "/boost/checkout"). The host is not read: a site's name is not
    what a link does."""
    from urllib.parse import unquote, urlsplit

    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return []
    text = " ".join(_PATH_SPLIT.split(unquote(f"{parts.path} {parts.query}"))).strip()
    if not text:
        return []
    found = destructive_words(text)
    return found + [w for w in money_words(text) if w not in found]


def commits(*texts: str | None) -> bool:
    """Does this name say its element publishes (COMMITS: Post, Share, Send), whole words only?"""
    return bool(_whole(_COMMITS_RE, texts))


def twin_key(text: str | None) -> str:
    """A name as the twin rule compares it: `normal`, look-alike letters folded to Latin, punctuation and symbols
    out, one space between words ("Pοst!" and "Post" read the same)."""
    low = normal(text).translate(_TO_LATIN)
    return " ".join("".join(c if c.isalnum() else " " for c in low).split())


def twin(name: str | None, names: Iterable[str]) -> bool:
    """Is `name` a twin of one of `names` (the flow's later publishing steps' names): the same words, or those words
    whole inside it ("Post now" holds "Post"), after twin_key on both?"""
    mine = f" {twin_key(name)} "
    return any(k and f" {k} " in mine for k in (twin_key(n) for n in names))


def closes_only(name: str | None) -> bool:
    """Does this name say it closes something without agreeing to anything (CLOSES)? The whole name is one of
    them, or one followed only by words that say what it closes ("Reject all cookies", "Close dialog"), never
    by what else it does ("Skip and post")."""
    for low in _forms(name):
        words = [w.strip(".!,") for w in low.split(" ")]
        for n in range(len(words), 0, -1):
            if " ".join(words[:n]) in _CLOSES and all(w in _CLOSED_THINGS for w in words[n:] if w):
                return True
    return False


# what may follow a close word in a name that only closes: what it closes, never another act
_CLOSED_THINGS = frozenset({"all", "cookies", "this", "dialog", "banner", "popup", "pop-up", "window", "tour",
                            "message", "notification", "notifications", "for", "now", "thanks", "ad", "offer",
                            "x", "×", "✕"})
