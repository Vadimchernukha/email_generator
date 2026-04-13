import streamlit as st
import pandas as pd
from unidecode import unidecode
import smtplib
import socket
import dns.resolver

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------
MAX_FORMATS = 8
SMTP_TIMEOUT = 10  # секунд на попытку подключения к почтовому серверу

# ---------------------------------------------------------------------------
# Генерация email-адресов
# ---------------------------------------------------------------------------

def generate_emails(first_name, last_name, domain) -> list[str]:
    """
    Возвращает список вероятных email-форматов для переданных данных.
    Применяет транслитерацию, нижний регистр и удаление пробелов.
    """

    def clean(value) -> str:
        if not value or isinstance(value, float):
            return ""
        return unidecode(str(value).strip().lower())

    f = clean(first_name)
    l = clean(last_name)  # noqa: E741
    d = clean(domain)

    if not d:
        return []

    emails = []

    if f and l:
        emails = [
            f"{f}.{l}@{d}",
            f"{f[0]}{l}@{d}",
            f"{f}@{d}",
            f"{f[0]}.{l}@{d}",
            f"{f}{l}@{d}",
            f"{f}{l[0]}@{d}",
            f"{f}.{l[0]}@{d}",
            f"{l}@{d}",
        ]
    elif f:
        emails = [f"{f}@{d}"]
    elif l:
        emails = [f"{l}@{d}"]

    return emails[:MAX_FORMATS]


# ---------------------------------------------------------------------------
# DNS: получение MX-записей домена (с кешированием)
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def get_mx_records(domain: str) -> list[str]:
    """
    Возвращает список MX-серверов домена, отсортированных по приоритету.
    Возвращает пустой список, если MX-записей нет.
    """
    try:
        records = dns.resolver.resolve(domain, "MX")
        mx_hosts = sorted(records, key=lambda r: r.preference)
        return [str(r.exchange).rstrip(".") for r in mx_hosts]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# SMTP: проверка одного email через RCPT TO
# ---------------------------------------------------------------------------

def smtp_check(email: str, mx_host: str, from_address: str = "verify@example.com") -> str:
    """
    Подключается к MX-серверу и проверяет email через SMTP-диалог.
    Возвращает один из статусов:
      - 'valid'      — сервер подтвердил адрес (250)
      - 'invalid'    — сервер отклонил адрес (550/551/553)
      - 'catch-all'  — сервер принял любой адрес (неотличим от valid без хака)
      - 'unverified' — сервер заблокировал проверку или таймаут
    """
    try:
        with smtplib.SMTP(timeout=SMTP_TIMEOUT) as smtp:
            smtp.connect(mx_host, 25)
            smtp.ehlo_or_helo_if_needed()
            smtp.mail(from_address)
            code, _ = smtp.rcpt(email)
            if code == 250:
                return "valid"
            elif code in (550, 551, 553):
                return "invalid"
            else:
                return "unverified"
    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected,
            socket.timeout, OSError):
        return "unverified"
    except Exception:
        return "unverified"


# ---------------------------------------------------------------------------
# Catch-all детектор: проверяем заведомо несуществующий адрес
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def is_catch_all(domain: str, mx_host: str) -> bool:
    """
    Посылает RCPT TO с заведомо случайным адресом.
    Если сервер отвечает 250 — он catch-all и доверять верификации нельзя.
    """
    fake = f"zz_no_such_user_xkq7@{domain}"
    result = smtp_check(fake, mx_host)
    return result == "valid"


# ---------------------------------------------------------------------------
# Основная функция верификации для одной строки
# ---------------------------------------------------------------------------

def verify_emails_for_row(emails: list[str], domain: str) -> tuple[str, str]:
    """
    Пробует найти валидный email среди кандидатов.
    Возвращает (best_email, status).

    Статусы:
      valid      — нашли подтверждённый адрес
      catch-all  — сервер принимает всё, нельзя отличить
      invalid    — все варианты отклонены
      no-mx      — у домена нет MX-записей
      unverified — сервер не отвечал / блокировал
    """
    if not emails:
        return ("", "unverified")

    mx_list = get_mx_records(domain)
    if not mx_list:
        return ("", "no-mx")

    mx = mx_list[0]

    # Проверяем catch-all один раз на домен
    if is_catch_all(domain, mx):
        # Возвращаем первый (наиболее популярный) формат, помечаем catch-all
        return (emails[0], "catch-all")

    # Перебираем кандидатов — возвращаем первый валидный
    last_status = "unverified"
    for email in emails:
        status = smtp_check(email, mx)
        if status == "valid":
            return (email, "valid")
        elif status == "invalid":
            last_status = "invalid"

    return ("", last_status)


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Генератор корпоративных Email", page_icon="📧")
st.title("Генератор корпоративных Email 📧")
st.markdown(
    """
    Загрузи CSV-файл с контактами — получи список вероятных корпоративных email-адресов  
    с попыткой SMTP-верификации прямо в браузере.  
    Обязательные колонки: **FirstName**, **LastName**, **Domain**.  
    Если в файле уже есть заполненная колонка **Email**, строка пропускается.
    """
)

# Опция верификации
verify_mode = st.checkbox(
    "Запустить SMTP-верификацию (медленнее, но отсеивает невалидные адреса)",
    value=True,
)

if verify_mode:
    st.info(
        "Статусы верификации: **valid** — адрес подтверждён | "
        "**invalid** — отклонён сервером | "
        "**catch-all** — сервер принимает всё (нельзя проверить) | "
        "**no-mx** — домен не принимает почту | "
        "**unverified** — сервер заблокировал проверку"
    )

uploaded_file = st.file_uploader("Загрузи CSV-файл", type=["csv"])

if uploaded_file is not None:
    try:
        df = pd.read_csv(uploaded_file)
    except Exception as e:
        st.error(f"Не удалось прочитать файл: {e}")
        st.stop()

    required_cols = {"FirstName", "LastName", "Domain"}
    missing = required_cols - set(df.columns)
    if missing:
        st.error(f"В файле отсутствуют обязательные колонки: {', '.join(missing)}")
        st.stop()

    st.info(f"Загружено строк: **{len(df)}**")

    if st.button("Сгенерировать email-адреса"):
        # Инициализируем колонки для сгенерированных адресов
        for i in range(1, MAX_FORMATS + 1):
            col_name = f"Generated_Email_{i}"
            if col_name not in df.columns:
                df[col_name] = ""

        # Колонки для результата верификации
        if verify_mode:
            df["Verified_Email"] = ""
            df["Email_Status"] = ""

        progress = st.progress(0, text="Обрабатываю строки...")
        total = len(df)

        for idx, row in df.iterrows():
            # Пропускаем строки с уже заполненным email
            if "Email" in df.columns:
                existing = row.get("Email", "")
                if pd.notna(existing) and str(existing).strip():
                    progress.progress(
                        (idx + 1) / total,
                        text=f"Строка {idx + 1} из {total} — пропущена (email есть)",
                    )
                    continue

            domain = str(row["Domain"]).strip() if pd.notna(row["Domain"]) else ""
            emails = generate_emails(row["FirstName"], row["LastName"], domain)

            # Записываем все сгенерированные варианты
            for i, email in enumerate(emails, start=1):
                df.at[idx, f"Generated_Email_{i}"] = email

            # SMTP-верификация
            if verify_mode and emails and domain:
                progress.progress(
                    (idx + 1) / total,
                    text=f"Строка {idx + 1} из {total} — верифицирую {domain}...",
                )
                best_email, status = verify_emails_for_row(emails, domain)
                df.at[idx, "Verified_Email"] = best_email
                df.at[idx, "Email_Status"] = status
            else:
                progress.progress(
                    (idx + 1) / total,
                    text=f"Строка {idx + 1} из {total}",
                )

        progress.empty()
        st.success(f"Готово! Обработано строк: {total}")

        # Краткая статистика по статусам
        if verify_mode and "Email_Status" in df.columns:
            st.subheader("Статистика верификации")
            stats = df["Email_Status"].value_counts().rename_axis("Статус").reset_index(name="Кол-во")
            st.dataframe(stats, use_container_width=True)

        st.subheader("Превью результата (первые 10 строк)")
        st.dataframe(df.head(10), use_container_width=True)

        csv_buffer = df.to_csv(index=False).encode("utf-8")
        st.download_button(
            label="Скачать результат (CSV)",
            data=csv_buffer,
            file_name="emails_generated.csv",
            mime="text/csv",
        )
