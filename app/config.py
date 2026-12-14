# app/config.py
from fastapi_mail import ConnectionConfig
from pydantic_settings import BaseSettings




class Settings(BaseSettings):
    NEWS_TRANSLATION_PORT: int | None = None
    PROJECT_NAME: str = "Projet DELTA"
    PROJECT_VERSION: str = "1.0.0"
    # Obligatoire et chargé depuis .env : aucune URL de base de données ni
    # aucun mot de passe ne doit être conservé dans le code source.
    DATABASE_URL: str

    SUPABASE_URL: str
    SUPABASE_KEY: str


    SECRET_KEY: str = "super-secret-key"
    ALGORITHM: str = "HS256"
    # Une session active est renouvelée par le middleware. Sans activité, le
    # jeton expire au bout de 24 heures et l'application exige une reconnexion.
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 24 * 60

    MAIL_USERNAME: str = ""
    MAIL_PASSWORD: str = ""
    MAIL_FROM: str = ""
    MAIL_PORT: int = 587
    MAIL_SERVER: str = ""
    MAIL_FROM_NAME: str = "Trade Care"
    MAIL_ENABLED: bool = True
    CONTACT_EMAIL: str = "imlogang009@gmail.com"
    # Port 587 : STARTTLS=true / SSL_TLS=false.
    # Port 465 : STARTTLS=false / SSL_TLS=true.
    MAIL_STARTTLS: bool = True
    MAIL_SSL_TLS: bool = False

    # Le scheduler reste actif par défaut pour préserver le comportement en
    # production. Le fichier .env.local le désactive sur cette machine.
    SCHEDULER_ENABLED: bool = True

    # Domaine utilisé pour transformer /static/... en URL absolue dans les PDF
    # et e-mails. Il peut être surchargé sans modifier le code.
    PUBLIC_BASE_URL: str = "https://trade-care.newtechnologiestg.com"
    whatsapp_token: str
    whatsapp_phone_number_id: str
    
    DOMAIN: str = "http://localhost:8000"
    

    class Config:
        env_file = (".env", ".env.local")
        env_file_encoding = "utf-8"
    
settings = Settings()

conf = ConnectionConfig(
    MAIL_USERNAME=settings.MAIL_USERNAME,
    MAIL_PASSWORD=settings.MAIL_PASSWORD,
    MAIL_FROM=settings.MAIL_FROM,
    MAIL_PORT=settings.MAIL_PORT,
    MAIL_SERVER=settings.MAIL_SERVER,
    MAIL_FROM_NAME=settings.MAIL_FROM_NAME,
    MAIL_STARTTLS=settings.MAIL_STARTTLS,
    MAIL_SSL_TLS=settings.MAIL_SSL_TLS,
    USE_CREDENTIALS=True,
)
