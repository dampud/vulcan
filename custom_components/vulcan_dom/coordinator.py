"""Koordynator: cykliczne pobieranie danych ucznia, wykrywanie nowości, zdarzenia HA."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import model as m
from .const import (
    CONF_QUIET_END,
    CONF_QUIET_START,
    CONF_SCAN_INTERVAL,
    DEFAULT_QUIET_END,
    DEFAULT_QUIET_START,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT,
    EVENT_TEXT_LIMIT,
    WINDOW_ATTENDANCE,
    WINDOW_EXAMS,
    WINDOW_HOMEWORK,
    WINDOW_SCHEDULE,
)
from .vulcan_client import ApiError, AuthError, TransportError, VulcanApi
from .vulcan_client.errors import PREMIUM_CODE

_LOGGER = logging.getLogger(__name__)

CATEGORIES = ("grades", "notes", "messages", "exams", "homework", "changes", "attendance")

# ile kluczy na kategorię pamiętamy, żeby nie wysłać drugi raz zdarzenia o tym samym
SEEN_LIMIT = 3000
# wiadomości: pełne pobranie co tyle, między nimi tylko przyrost (lastSyncDate)
MESSAGES_FULL_RESYNC = timedelta(hours=24)
# zapas na różnice stref/zegarów między HA a serwerem szkoły
MESSAGES_OVERLAP = timedelta(hours=6)
# jak głęboko sięga "pełne" pobranie skrzynki. Bez tego ograniczenia szło się po całą
# historię konta: przy dużej skrzynce pierwsze odświeżenie nie mieściło się w limicie
# czasu na setup wpisu i HA przerywał konfigurację integracji. Licznik nieprzeczytanych
# i lista ostatnich wiadomości nie potrzebują archiwum sprzed lat.
MESSAGES_HISTORY = timedelta(days=120)
# ile stron (po 500 rekordów) wolno pobrać dla skrzynki w jednym przebiegu
MESSAGES_MAX_PAGES = 8
# w ciszy nocnej plan (tylko on) pobieramy nie częściej niż co tyle
QUIET_SCHEDULE_EVERY = timedelta(hours=1)


def _short(text: str | None) -> str:
    text = (text or "").strip()
    return text if len(text) <= EVENT_TEXT_LIMIT else text[: EVENT_TEXT_LIMIT - 1] + "…"


class VulcanCoordinator(DataUpdateCoordinator[dict[int, m.PupilData]]):
    """Dane wszystkich uczniów z jednego konta (klucz: Pupil.Id).

    Nie LoginId: to identyfikator konta logowania, a rodzic z kilkorgiem dzieci w tej
    samej szkole ma jeden login dla wszystkich — klucz po LoginId zlewał dzieci w jedno.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: VulcanApi) -> None:
        minutes = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(minutes=minutes),
        )
        self.api = api
        self.accounts: list[dict] = []
        self._store: Store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.seen")
        self._seen: dict[str, dict[str, list[str]]] | None = None
        self._messages: dict[int, dict[str, m.Message]] = {}
        self._messages_synced: dict[int, datetime] = {}
        # Pupil.Id -> powód, gdy serwer odmawia skrzynki na stałe (kod 111, brak usługi
        # rozszerzonej). To nie jest „zero wiadomości", tylko brak dostępu — sensor
        # nieprzeczytanych idzie wtedy w `unavailable`, a powód trafia do diagnostyki.
        self.messages_blocked: dict[int, str] = {}
        # Pierwsze pobranie leci bez skrzynki. Setup wpisu jest blokujący: dopóki
        # async_config_entry_first_refresh nie wróci, HA nie kończy fazy startu.
        # Skrzynka jest największa i najwolniejsza, a przy niedostępnym DNS albo
        # wolnej sieci potrafi wisieć minutami — i wtedy to NIE jest już problem
        # tej integracji, tylko całego startu HA. Wiadomości dociągamy zaraz po
        # starcie, w tle (patrz enable_messages()).
        self._skip_messages = True
        self.last_sync = None
        self.last_schedule_sync = None
        self.force_next = False

    # --- cisza nocna ---------------------------------------------------------

    def _quiet_now(self) -> bool:
        opts = self.config_entry.options
        start = opts.get(CONF_QUIET_START, DEFAULT_QUIET_START)
        end = opts.get(CONF_QUIET_END, DEFAULT_QUIET_END)
        hour = dt_util.now().hour
        if start == end:
            return False
        return (start <= hour or hour < end) if start > end else (start <= hour < end)

    # --- pobieranie ----------------------------------------------------------

    async def _async_update_data(self) -> dict[int, m.PupilData]:
        if self.data and self._quiet_now() and not self.force_next:
            # Cisza nocna wstrzymuje pełne odpytywanie, ale nie plan: szkoły wpisują
            # odwołania i zastępstwa na jutro wieczorem, a bez tego HA widział je
            # dopiero rano (25.10: odwołana lekcja wpisana po 20:00 nie dotarła
            # do sensorów ani kalendarza, choć usługa `schedule` już ją zwracała).
            if self._schedule_due():
                return await self._refresh_schedule_only()
            return self.data
        self.force_next = False
        try:
            self.accounts = await self.api.accounts()
            pupils = await asyncio.gather(*(self._fetch_pupil(acc) for acc in self.accounts))
        except AuthError as err:
            raise ConfigEntryAuthFailed(f"urządzenie odrzucone przez eduVULCAN: {err}") from err
        except (TransportError, ApiError) as err:
            raise UpdateFailed(str(err)) from err
        data = {p.pupil_id: p for p in pupils}
        self.last_sync = dt_util.utcnow()
        self.last_schedule_sync = self.last_sync
        await self._detect_changes(data)
        return data

    def _schedule_due(self) -> bool:
        last = self.last_schedule_sync or self.last_sync
        return last is None or dt_util.utcnow() - last >= QUIET_SCHEDULE_EVERY

    async def _refresh_schedule_only(self) -> dict[int, m.PupilData]:
        """Sam plan z zastępstwami — jedno żądanie na ucznia, reszta danych bez zmian."""
        today = dt_util.now().date()
        s_from, s_to = m.window(today, *WINDOW_SCHEDULE)
        data = dict(self.data)
        for acc in self.accounts:
            unit, pupil = acc.get("Unit") or {}, acc.get("Pupil") or {}
            pupil_id = pupil.get("Id")
            if pupil_id not in data or not unit.get("RestURL"):
                continue
            try:
                raw, free_days = await asyncio.gather(
                    self.api.schedule(unit["RestURL"], pupil_id, s_from, s_to),
                    self.api.vacations(unit["RestURL"], pupil_id, s_from, s_to, acc["ConstituentUnit"]["Id"]),
                )
            except AuthError as err:
                raise ConfigEntryAuthFailed(f"urządzenie odrzucone przez eduVULCAN: {err}") from err
            except (TransportError, ApiError) as err:
                # nocny dodatek — błąd nie psuje encji, spróbujemy przy kolejnym przebiegu
                _LOGGER.debug("plan w ciszy nocnej nie pobrany: %s", err)
                return self.data
            data[pupil_id] = replace(data[pupil_id], lessons=m.parse_all(m.parse_lesson, raw), free_days=free_days)
        self.last_schedule_sync = dt_util.utcnow()
        await self._detect_changes(data)
        return data

    async def async_merge_day(self, pupil_id: int, day, lessons: list[m.Lesson]) -> None:
        """Wstawia świeży plan jednego dnia (z usługi `schedule`) do danych encji.

        Usługa pyta serwer na żywo; bez tego jej odpowiedź i encje (sensor zmian,
        kalendarz, pierwsza lekcja) potrafiły się rozjechać aż do następnego odświeżenia.
        """
        if not self.data or pupil_id not in self.data:
            return
        pupil = self.data[pupil_id]
        reszta = [l for l in pupil.lessons if l.day != day and l.previous_day != day]
        nowe = sorted(reszta + list(lessons), key=lambda l: l.start)
        if nowe == sorted(pupil.lessons, key=lambda l: l.start):
            return
        data = {**self.data, pupil_id: replace(pupil, lessons=nowe)}
        await self._detect_changes(data)
        self.async_set_updated_data(data)

    async def _fetch_pupil(self, acc: dict) -> m.PupilData:
        unit = acc.get("Unit") or {}
        pupil = acc.get("Pupil") or {}
        rest, pid, login_id = unit.get("RestURL"), pupil.get("Id"), pupil.get("LoginId")
        if not rest or pid is None or login_id is None:
            raise UpdateFailed("konto bez Unit.RestURL / Pupil.Id — nieoczekiwany kształt odpowiedzi")
        today = dt_util.now().date()
        box = (acc.get("MessageBox") or {}).get("GlobalKey")
        period = next((p for p in acc.get("Periods") or [] if p.get("Current")), None)

        s_from, s_to = m.window(today, *WINDOW_SCHEDULE)
        e_from, e_to = m.window(today, *WINDOW_EXAMS)
        h_from, h_to = m.window(today, *WINDOW_HOMEWORK)
        f_from, f_to = m.window(today, *WINDOW_ATTENDANCE)

        async def none():
            return None

        schedule, free_days, exams, homework, grades, notes, messages, attendance = await asyncio.gather(
            self.api.schedule(rest, pid, s_from, s_to),
            self.api.vacations(rest, pid, s_from, s_to, acc["ConstituentUnit"]["Id"]),
            self._osobno("sprawdziany", self.api.exams(rest, pid, e_from, e_to), []),
            self._osobno("zadania", self.api.homework(rest, pid, h_from, h_to), []),
            self._osobno(
                "oceny",
                self.api.grades(rest, pid, unit.get("Id"), period["Id"]) if period else none(),
                [],
            ),
            self._osobno("uwagi", self.api.notes(rest, pid), []),
            self._fetch_messages_safe(rest, pid, box),
            self._osobno("frekwencja", self.api.lessons(rest, pid, f_from, f_to), []),
        )

        return m.PupilData(
            pupil_id=pid,
            login_id=login_id,
            name=f"{pupil.get('FirstName', '')} {pupil.get('Surname', '')}".strip(),
            lessons=m.parse_all(m.parse_lesson, schedule),
            free_days=free_days,
            exams=m.parse_all(m.parse_exam, exams),
            homework=m.parse_all(m.parse_homework, homework),
            grades=m.parse_all(m.parse_grade, grades),
            notes=m.parse_all(m.parse_note, notes),
            attendance=m.parse_all(m.parse_attendance, attendance),
            messages=messages,
            lucky_number=await self._fetch_lucky(acc, rest, pid, today),
        )

    async def _fetch_lucky(self, acc: dict, rest: str, pid: int, today) -> int | None:
        constituent = (acc.get("ConstituentUnit") or {}).get("Id")
        if constituent is None:
            return None
        try:
            raw = await self.api.lucky_number(rest, pid, constituent, today)
        except (ApiError, TransportError):
            return None  # szkoła może nie losować numerka
        return (raw or {}).get("Number") or None

    def enable_messages(self) -> None:
        """Od następnego odświeżenia pobieramy też skrzynkę (wołane po setupie wpisu)."""
        self._skip_messages = False

    async def _osobno(self, nazwa: str, coro, awaryjne):
        """Pozwala jednej kategorii paść bez zabierania reszty.

        Serwer szkoły potrafi oddać dla pojedynczego zasobu odpowiedź, której nie da się
        sparsować (widziane na ocenach: "niepoprawny JSON"). Bez tego opakowania taki
        jednorazowy błąd przewracał całe odświeżenie i wszystkie encje szły w
        `unavailable`, choć plan, sprawdziany i frekwencja przyszły poprawnie.
        """
        try:
            return await coro
        except (ApiError, TransportError) as err:
            _LOGGER.warning("Nie udało się pobrać: %s (%s) — reszta danych bez zmian", nazwa, err)
            return awaryjne

    async def _fetch_messages_safe(self, rest: str, pid: int, box: str | None) -> list[m.Message]:
        """Skrzynka nie może przewrócić całej integracji.

        Jest największa i najwolniejsza ze wszystkich kategorii, a plan lekcji, oceny i
        sprawdziany są od niej niezależne. Gdy jej pobranie padnie, oddajemy to, co już
        mieliśmy, i lecimy dalej — bez tego pojedynczy błąd skrzynki zabierał użytkownikowi
        wszystkie encje naraz.
        """
        if self._skip_messages:
            return []
        try:
            messages = await self._fetch_messages(rest, pid, box)
        except ApiError as err:
            if err.code != PREMIUM_CODE:
                return self._cached_messages(pid, err)
            reason = f"brak usługi rozszerzonej ({err})"
            if self.messages_blocked.get(pid) != reason:
                _LOGGER.warning("Skrzynka niedostępna: %s — sensor wiadomości będzie niedostępny", reason)
            else:
                _LOGGER.debug("Skrzynka nadal niedostępna: %s", reason)
            self.messages_blocked[pid] = reason
            return []
        except TransportError as err:
            return self._cached_messages(pid, err)
        if self.messages_blocked.pop(pid, None):
            _LOGGER.info("Skrzynka znów dostępna")
        return messages

    def _cached_messages(self, pid: int, err: Exception) -> list[m.Message]:
        """Przejściowa awaria: oddajemy to, co już mieliśmy."""
        _LOGGER.warning("Nie udało się pobrać skrzynki (%s) — pozostałe dane bez zmian", err)
        return sorted(
            (self._messages.get(pid) or {}).values(),
            key=lambda x: (x.sent is not None, x.sent),
        )

    async def _fetch_messages(self, rest: str, pid: int, box: str | None) -> list[m.Message]:
        """Pełne pobranie raz na dobę, poza tym tylko to, co się zmieniło od ostatniego razu.

        Skrzynka bywa na tysiące wiadomości, a przyrost zwraca też te, którym zmienił się
        ReadAt — licznik nieprzeczytanych nadąża. Scalamy po kluczu wiadomości.
        """
        if not box:
            return []
        now = dt_util.now()
        since = self._messages_synced.get(pid)
        full = since is None or (now - since) >= MESSAGES_FULL_RESYNC
        # pełne pobranie sięga MESSAGES_HISTORY wstecz, nie po całą historię konta
        od = now - MESSAGES_HISTORY if full else since - MESSAGES_OVERLAP
        raw = await self.api.messages_received(rest, pid, box, since=od, max_pages=MESSAGES_MAX_PAGES)
        store = {} if full else dict(self._messages.get(pid) or {})
        for msg in m.parse_all(m.parse_message, raw):
            store[msg.key] = msg
        self._messages[pid] = store
        self._messages_synced[pid] = now
        return sorted(store.values(), key=lambda x: (x.sent is not None, x.sent))


    def account_for(self, pupil_id: int) -> dict:
        return next(a for a in self.accounts if a["Pupil"]["Id"] == pupil_id)

    # --- nowości → zdarzenia -------------------------------------------------

    async def _detect_changes(self, data: dict[int, m.PupilData]) -> None:
        if self._seen is None:
            self._seen = await self._store.async_load() or {}
        dirty = False
        for pupil_id, pupil in data.items():
            seen = self._seen.setdefault(str(pupil_id), {})
            current = {
                "grades": {g.key: g for g in pupil.grades},
                "notes": {n.key: n for n in pupil.notes},
                "messages": {x.key: x for x in pupil.messages},
                "exams": {e.key: e for e in pupil.exams},
                "homework": {h.key: h for h in pupil.homework},
                "changes": {m.lesson_change_key(l): l for l in pupil.lessons if l.changed or l.cancelled},
                # tylko to, co czeka na usprawiedliwienie — usprawiedliwiona nieobecność
                # wypada z kluczy i nie wywołuje drugiego zdarzenia
                "attendance": {a.key: a for a in pupil.to_justify()},
            }
            for cat in CATEGORIES:
                keys = current[cat]
                if cat in seen:  # pierwsze pobranie kategorii = stan bazowy, bez zdarzeń
                    known = set(seen[cat])
                    for key, item in keys.items():
                        if key not in known:
                            self._fire(cat, pupil, item)
                # bieżące klucze z przodu, starsze za nimi; przycinamy od końca, więc
                # z listy wypadają najstarsze, a nie te, które akurat są dalej w alfabecie
                older = [k for k in seen.get(cat, []) if k not in keys]
                fresh = (list(keys) + older)[:SEEN_LIMIT]
                if fresh != seen.get(cat):
                    seen[cat], dirty = fresh, True
        if dirty:  # skrzynka potrafi mieć tysiące kluczy — nie przepisujemy pliku co odświeżenie
            await self._store.async_save(self._seen)

    def _fire(self, cat: str, pupil: m.PupilData, item) -> None:
        base = {"pupil": pupil.name, "pupil_id": pupil.pupil_id, "login_id": pupil.login_id}
        if cat == "grades":
            data = {"type": "new_grade", "subject": item.subject, "grade": item.value,
                    "column": item.column, "weight": item.weight, "teacher": item.teacher}
        elif cat == "notes":
            data = {"type": "new_note", "positive": item.positive, "category": item.category,
                    "content": _short(item.content), "teacher": item.teacher,
                    "date": item.day.isoformat() if item.day else None}
        elif cat == "messages":
            data = {"type": "new_message", "subject": item.subject, "sender": item.sender,
                    "content": _short(item.content), "message_key": item.key,
                    "sent": item.sent.isoformat() if item.sent else None}
        elif cat == "exams":
            data = {"type": "new_exam", "subject": item.subject, "kind": item.kind,
                    "content": _short(item.content), "date": item.day.isoformat()}
        elif cat == "homework":
            data = {"type": "new_homework", "subject": item.subject,
                    "content": _short(item.content), "date": item.day.isoformat()}
        elif cat == "attendance":
            data = {"type": "absence_to_justify", "subject": item.subject,
                    "date": item.day.isoformat(), "lesson": item.position,
                    "kind": item.kind, "late": item.late,
                    "lesson_class_id": item.lesson_class_id}
        else:
            data = {"type": "schedule_change", "subject": item.subject, "date": item.day.isoformat(),
                    "lesson": item.position, "start": item.start.isoformat(), "cancelled": item.cancelled,
                    "teacher": item.teacher, "room": item.room, "note": item.change_note,
                    "change_type": item.change_type,
                    "previous_start": item.previous_start.isoformat() if item.previous_start else None,
                    "previous_end": item.previous_end.isoformat() if item.previous_end else None}
        self.hass.bus.async_fire(EVENT, {**base, **data})
