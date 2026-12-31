"""Constants and section definitions for the Min Sundhed monitor."""
from pathlib import Path

# Project root (repo / folder containing sundhed_monitor.py and monitor/)
BASE_DIR = Path(__file__).resolve().parent.parent

# Client constants captured from the Min Sundhed iOS app
DEFAULT_API_KEY = "D993A2A3-5CE0-406C-B878-1F7867AA9E5F"
APP_UA = "MinSundhed/139501 CFNetwork/3896.300.71.2.4 Darwin/27.3.0"
APP_VERSION = "3.9.0"
LOGIN_SVC_API_KEY = "90F61B3F-6867-49C6-A854-9343EC1EA183"

# API hosts
H_APPT = "minsundhedaftale.app.sundhed.dk"
H_MED = "minsundhedmedicin.app.sundhed.dk"
H_TL = "minsundhedtimeline.app.sundhed.dk"
H_VACC = "minsundhedvaccination.app.sundhed.dk"
H_LOGIN = "mobillogin.app.sundhed.dk"
H_CORE = "minsundhedcore.app.sundhed.dk"
H_LOGIN_SVC = "mobilloginservice.app.sundhed.dk"
H_DENTIST = "minsundheddentist.app.sundhed.dk"
H_BEHANDLERE = "minsundhedbehandlere.app.sundhed.dk"
H_HENV = "minsundhedhenvisning.app.sundhed.dk"
H_ORGAN = "minsundhedorgandonation.app.sundhed.dk"
H_CONSENT = "minsundhedconsent.app.sundhed.dk"

# Alert defaults
DEFAULT_NTFY_TOPIC = ""  # set via --ntfy, SUNDHED_NTFY_TOPIC or monitor/alert_config.json
NTFY_SERVER = "https://ntfy.sh"

# Per-person state sections (key, display label)
SECTIONS = [
    ("appointments", "Aftaler (kommende)"),
    ("medicine", "Medicinkort"),
    ("medicine_meta", "Medicinkort (status)"),
    ("vaccinations", "Vaccinationer"),
    ("labs", "Prøvesvar (liste)"),
    ("biochemistry", "Prøvesvar (detaljer)"),
    ("microbiology", "Mikrobiologi (detaljer)"),
    ("pathology", "Patologi (detaljer)"),
    ("journals", "Journaler (liste)"),
    ("journal_details", "Journaler (detaljer)"),
    ("journal_notes", "Journalnotater (liste)"),
    ("journal_note_texts", "Journalnotater (tekst)"),
    ("radiology", "Røntgen/scanner (liste)"),
    ("radiology_details", "Røntgen/scanner (beskrivelse)"),
    ("timeline_all", "Tidslinje (alt)"),
    ("dentist", "Tandlæge"),
    ("minbehandler", "Egen læge"),
    ("referrals", "Henvisninger"),
    ("prescription_dispensings", "Apotekudleveringer"),
    ("cave", "CAVE / allergier"),
    ("organdonation", "Organdonation"),
    ("consent", "Samtykke"),
    ("health_persons", "Sundhedspersoner (AutReg)"),
]

# App-level config sections (not per person)
CONFIG_SECTIONS = [
    ("featureflags", "Feature flags (/api/v2/featureflags/2)"),
    ("forceupdate", "Force update (/api/v1/forceupdate)"),
    ("promotions", "Promotions (/api/v1/promotions)"),
    ("news", "News (/api/v1/news)"),
]
