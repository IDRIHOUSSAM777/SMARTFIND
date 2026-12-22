from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, UploadFile, File
from fastapi.responses import StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import or_, func
from io import BytesIO
from collections import Counter
from security import anomaly_detection as sec
from typing import List

from data import models
from data import schemas
from data.rate_limit import limiter
from data.redis_client import redis_client, publish_user_event
from slowapi.util import get_remote_address
import auth
from security.redaction import public_objet
from data.database import get_db

import hashlib
import hmac
import json
import re
import secrets
import string
import os
from config import require_env
import time

try:
    import sib_api_v3_sdk
    from sib_api_v3_sdk.rest import ApiException as BrevoApiException
except ImportError:
    sib_api_v3_sdk = None
    BrevoApiException = Exception

# Configuration Brevo — plan gratuit : 300 emails / jour
# Sender vérifié obligatoire (Expéditeurs, domaine, IP)
BREVO_API_KEY = os.getenv("BREVO_API_KEY")
EMAIL_FROM = os.getenv("EMAIL_FROM")  # Doit être vérifié côté Brevo
EMAIL_FROM_NAME = os.getenv("EMAIL_FROM_NAME", "SmartFind")

_brevo_client = None

def _get_brevo_client():
    """Client Brevo lazy — une seule instance réutilisée."""
    global _brevo_client
    if _brevo_client is None and BREVO_API_KEY and sib_api_v3_sdk:
        config = sib_api_v3_sdk.Configuration()
        config.api_key["api-key"] = BREVO_API_KEY
        _brevo_client = sib_api_v3_sdk.TransactionalEmailsApi(
            sib_api_v3_sdk.ApiClient(config)
        )
    return _brevo_client


# Message générique — ne révèle jamais l'existence ou non d'un compte
GENERIC_INVALID_CODE_MSG = "Code invalide ou expiré"
GENERIC_EMAIL_SENT_MSG = "Si cet email est enregistré, un code a été envoyé."

# Paramètres OTP
OTP_MAX_ATTEMPTS = 5
OTP_TTL_MINUTES = 5
OTP_DIGITS = int(os.getenv("OTP_DIGITS", 8))
OTP_DAILY_FAIL_BUDGET = int(os.getenv("OTP_DAILY_FAIL_BUDGET", 15))

# Pepper serveur pour HMAC — rend les rainbow tables inutilisables
# Variable obligatoire (aucune valeur par défaut)
OTP_PEPPER = require_env("OTP_PEPPER").encode("utf-8")

# Compte admin unique : email fixe, mot de passe lu depuis l'environnement.
# Si ADMIN_PASSWORD est absent, la connexion admin est désactivée.
ADMIN_EMAIL = "admin@smartfind.com"
ADMIN_PASSWORD = (os.getenv("ADMIN_PASSWORD") or "").strip()

# Flag debug — gate les print() sensibles (codes OTP en console)
DEBUG_MODE = os.getenv("DEBUG") == "1"

# Monitoring SMTP
SMTP_ALERT_THRESHOLD = 5

from datetime import datetime, timedelta


def hash_otp(code: str) -> str:
    """HMAC-SHA256 avec pepper serveur — un leak DB seul ne suffit pas à casser les codes."""
    return hmac.new(OTP_PEPPER, code.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_otp(code: str, stored_hash: str | None) -> bool:
    """Compare en temps constant pour éviter les timing attacks."""
    if not stored_hash:
        return False
    return hmac.compare_digest(hash_otp(code), stored_hash)


def generate_otp() -> str:
    """OTP N chiffres avec secrets (crypto-random). Par défaut 8 chiffres → 10^8 possibilités."""
    return "".join(secrets.choice(string.digits) for _ in range(OTP_DIGITS))


def validate_password(password: str) -> None:
    """Lève HTTPException(400) si le mot de passe est trop faible."""
    if len(password) < 8:
        raise HTTPException(status_code=400, detail="Le mot de passe doit contenir au moins 8 caractères")
    if not re.search(r"[A-Za-z]", password):
        raise HTTPException(status_code=400, detail="Le mot de passe doit contenir au moins une lettre")
    if not re.search(r"\d", password):
        raise HTTPException(status_code=400, detail="Le mot de passe doit contenir au moins un chiffre")


# ----- Budget de tentatives cumulé 24h (anti-bypass via /resend-otp) -----

def _daily_fail_key(email: str) -> str:
    return f"otp:daily_failures:{email.lower()}"


def check_daily_failure_budget(email: str) -> None:
    """Bloque si l'utilisateur a dépassé son budget d'échecs sur 24h."""
    try:
        val = redis_client.get(_daily_fail_key(email))
        if val and int(val) >= OTP_DAILY_FAIL_BUDGET:
            raise HTTPException(
                status_code=429,
                detail="Trop de tentatives échouées. Réessayez dans 24 heures.",
            )
    except HTTPException:
        raise
    except Exception as e:
        # Redis indisponible → on fail-open (dispo > sécurité sur ce contrôle secondaire)
        print(f"⚠️ Redis indisponible (check budget) : {e}")


def increment_daily_failures(email: str) -> None:
    """Incrémente le compteur cumulé avec TTL 24h. Persiste cross-/resend-otp."""
    try:
        key = _daily_fail_key(email)
        pipe = redis_client.pipeline()
        pipe.incr(key)
        pipe.expire(key, 86400)  # 24h
        pipe.execute()
    except Exception as e:
        print(f"⚠️ Redis indisponible (incr budget) : {e}")


def reset_daily_failures(email: str) -> None:
    """Réinitialise le compteur après succès."""
    try:
        redis_client.delete(_daily_fail_key(email))
    except Exception:
        pass


# ----- Rate-limit compound key (IP + email) -----

def ip_and_email_key(request: Request) -> str:
    """
    Clé slowapi combinant IP + email du corps JSON pour bloquer à la fois :
    - un botnet qui tape plein d'emails depuis plein d'IPs (côté IP)
    - un attaquant qui change d'IP mais vise un email précis (côté email)
    """
    ip = get_remote_address(request)
    # Le corps n'est pas encore parsé par FastAPI à ce stade ; on retombe sur l'IP seule
    # si on ne peut pas lire l'email. slowapi cumule déjà sur plusieurs endpoints.
    try:
        email = getattr(request.state, "rl_email", None)
        if email:
            return f"{ip}:{email.lower()}"
    except Exception:
        pass
    return ip


# ----- Monitoring SMTP (alerte si trop d'échecs consécutifs) -----

SMTP_FAIL_KEY = "smtp:consecutive_failures"


def _register_smtp_success():
    try:
        redis_client.delete(SMTP_FAIL_KEY)
    except Exception:
        pass


def _register_smtp_failure():
    try:
        count = redis_client.incr(SMTP_FAIL_KEY)
        redis_client.expire(SMTP_FAIL_KEY, 3600)
        if count >= SMTP_ALERT_THRESHOLD:
            print(f"🚨 ALERTE SMTP : {count} échecs consécutifs — vérifier credentials / quota")
    except Exception:
        pass


def send_email(to_email: str, subject: str, html_body: str, max_retries: int = 2) -> bool:
    """
    Envoie un email HTML via l'API Brevo (ex-Sendinblue) avec retry sur 5xx.
    Retourne True si accepté, False sinon.

    Codes Brevo :
        201 Created       → email accepté et queued
        400               → payload invalide (email mal formé, HTML cassé)
        401               → clé API invalide
        402               → quota quotidien atteint
        403               → sender non vérifié
        4xx (hors 429)    → pas de retry
        429 / 5xx / réseau → retry exponentiel
    """
    client = _get_brevo_client()
    if client is None or not EMAIL_FROM or not sib_api_v3_sdk:
        print("⚠️  Brevo non configuré (BREVO_API_KEY / EMAIL_FROM manquants, ou sib_api_v3_sdk non installé).")
        return True # Return true to simulate success in dev if missing

    payload = sib_api_v3_sdk.SendSmtpEmail(
        sender={"email": EMAIL_FROM, "name": EMAIL_FROM_NAME},
        to=[{"email": to_email}],
        subject=subject,
        html_content=html_body,
        tags=["transactional-otp"],
        headers={"X-Entity-Ref-ID": f"otp-{int(time.time())}-{to_email}"},
    )

    last_err = None
    for attempt in range(1, max_retries + 2):
        try:
            response = client.send_transac_email(payload)
            message_id = getattr(response, "message_id", None)
            print(f"✉️  Email envoyé à {to_email} (Brevo id={message_id}, essai {attempt})")
            _register_smtp_success()
            return True

        except BrevoApiException as e:
            status = e.status
            if status and 400 <= status < 500 and status != 429:
                _register_smtp_failure()
                return False


        except Exception as e:
            last_err = e
            print(f"⚠️  Brevo exception essai {attempt}/{max_retries + 1} : {e}")

        if attempt <= max_retries:
            time.sleep(2 ** (attempt - 1))  # 1s, 2s, 4s

    print(f"❌ Envoi Brevo définitivement échoué pour {to_email} : {last_err}")
    _register_smtp_failure()
    return False


def _debug_log_otp(tag: str, email: str, code: str):
    """Log console de l'OTP — uniquement si DEBUG=1. NE JAMAIS activer en prod."""
    if DEBUG_MODE:
        print(f"📧 [{tag}] Code pour {email} : {code}")

def get_html_template(prenom: str, code: str, is_reset=False, is_change=False):
    if is_reset:
        title = "Réinitialisation de votre mot de passe"
        intro = "Nous avons reçu une demande de réinitialisation du mot de passe associé à votre compte."
        action_text = "Saisissez le code de sécurité ci-dessous dans l'application pour définir un nouveau mot de passe."
        disclaimer = "Si vous n'êtes pas à l'origine de cette demande, ignorez simplement cet email — votre mot de passe actuel restera inchangé."
    elif is_change:
        title = "Modification de votre mot de passe"
        intro = "Une demande de modification de mot de passe a été initiée depuis votre espace profil."
        action_text = "Saisissez le code de sécurité ci-dessous pour confirmer et valider votre nouveau mot de passe."
        disclaimer = "Si vous n'êtes pas à l'origine de cette demande, ignorez cet email et votre mot de passe actuel sera conservé."
    else:
        title = "Vérification de votre adresse email"
        intro = "Merci d'avoir créé un compte SmartFind. Pour finaliser votre inscription, veuillez confirmer votre adresse email."
        action_text = "Saisissez le code de sécurité ci-dessous dans l'application pour activer votre compte."
        disclaimer = "Si vous n'êtes pas à l'origine de cette inscription, vous pouvez ignorer ce message en toute sécurité."

    # Espaces insécables pour éviter un retour à la ligne disgracieux du code OTP
    code_spaced = "&nbsp;".join(list(code))

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
</head>
<body style="margin:0; padding:0; background-color:#f4f6fb; font-family:'Segoe UI', Helvetica, Arial, sans-serif; color:#1e293b;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f6fb; padding:32px 16px;">
        <tr>
            <td align="center">
                <table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px; width:100%; background-color:#ffffff; border-radius:12px; overflow:hidden; box-shadow:0 2px 8px rgba(15,23,42,0.06);">
                    <!-- En-tête -->
                    <tr>
                        <td style="background-color:#1e3a8a; padding:28px 32px; text-align:left;">
                            <div style="font-size:20px; font-weight:600; letter-spacing:1px; color:#ffffff;">SMARTFIND</div>
                            <div style="font-size:13px; color:#c7d2fe; margin-top:4px;">Smart Building — Gestion des équipements</div>
                        </td>
                    </tr>

                    <!-- Corps -->
                    <tr>
                        <td style="padding:36px 40px 16px 40px;">
                            <h1 style="font-size:20px; font-weight:600; color:#0f172a; margin:0 0 16px 0;">{title}</h1>
                            <p style="font-size:15px; line-height:1.6; color:#334155; margin:0 0 12px 0;">Bonjour <strong>{prenom}</strong>,</p>
                            <p style="font-size:15px; line-height:1.6; color:#334155; margin:0 0 12px 0;">{intro}</p>
                            <p style="font-size:15px; line-height:1.6; color:#334155; margin:0 0 24px 0;">{action_text}</p>
                        </td>
                    </tr>

                    <!-- Code OTP -->
                    <tr>
                        <td style="padding:0 40px 8px 40px;" align="center">
                            <div style="display:inline-block; background-color:#f1f5f9; border:1px solid #e2e8f0; border-radius:10px; padding:20px 28px;">
                                <div style="font-size:12px; text-transform:uppercase; letter-spacing:1.5px; color:#64748b; margin-bottom:8px;">Code de vérification</div>
                                <div style="font-size:30px; font-weight:700; letter-spacing:6px; color:#1e3a8a; font-family:'Courier New', Consolas, monospace;">{code_spaced}</div>
                            </div>
                        </td>
                    </tr>

                    <!-- Validité -->
                    <tr>
                        <td style="padding:16px 40px 24px 40px;" align="center">
                            <p style="font-size:13px; color:#64748b; margin:0;">Ce code est valable pendant <strong>5 minutes</strong>. Ne le partagez avec personne.</p>
                        </td>
                    </tr>

                    <!-- Disclaimer sécurité -->
                    <tr>
                        <td style="padding:0 40px 32px 40px;">
                            <div style="background-color:#fef3c7; border-left:3px solid #f59e0b; padding:12px 16px; border-radius:4px;">
                                <p style="font-size:13px; line-height:1.5; color:#78350f; margin:0;">{disclaimer}</p>
                            </div>
                        </td>
                    </tr>

                    <!-- Pied de page -->
                    <tr>
                        <td style="background-color:#f8fafc; padding:20px 40px; border-top:1px solid #e2e8f0;" align="center">
                            <p style="font-size:12px; color:#64748b; margin:0 0 4px 0;">Cet email a été envoyé automatiquement, merci de ne pas y répondre.</p>
                            <p style="font-size:12px; color:#94a3b8; margin:0;">&copy; 2026 SmartFind — USTHB. Tous droits réservés.</p>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
</body>
</html>"""

router = APIRouter(tags=["Auth & Utilisateurs"])


# ─────────────────────────────────────────────────────────────────────
#  Inscription en 2 étapes : éviter les comptes fantômes
# ─────────────────────────────────────────────────────────────────────
#
# Flow corrigé :
#   1. POST /signup/request  → génère un OTP, stocké en Redis 15min,
#                              envoie l'email. AUCUNE écriture en BDD.
#   2. POST /signup/confirm  → vérifie l'OTP depuis Redis. Si valide,
#                              CRÉE l'utilisateur en BDD avec
#                              est_verifie=True et status='pending'.
#                              L'admin reçoit la demande à approuver.
#
# Avantage : si l'user abandonne entre 1 et 2, rien en BDD. Pas de
# garbage. Pas de comptes "à demi-créés" qu'il faut nettoyer.
#
# Les anciens endpoints /signup et /verify-email restent pour compat.
# ─────────────────────────────────────────────────────────────────────

_SIGNUP_REDIS_KEY = "signup:otp:{email}"   # hash OTP, TTL 15min
_SIGNUP_TTL_SECONDS = 15 * 60


@router.post("/signup/request")
@limiter.limit("3/minute", key_func=ip_and_email_key)
def signup_request(
    request: Request,
    payload: schemas.UserCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Étape 1 : envoie l'OTP par email SANS créer le compte.

    Validations :
      - mot de passe format OK
      - email pas déjà utilisé par un compte vérifié
      - rate limit 3/min (anti-spam)
    """
    request.state.rl_email = payload.email
    validate_password(payload.password)

    # Empêche le signup si un compte vérifié existe déjà
    existing = db.query(models.Utilisateur).filter(
        models.Utilisateur.email == payload.email
    ).first()
    if existing and existing.est_verifie:
        raise HTTPException(status_code=400, detail="Email déjà utilisé")

    # Génère et stocke l'OTP dans Redis (pas en BDD)
    verification_code = generate_otp()
    code_hashed = hash_otp(verification_code)
    try:
        from data.redis_client import redis_client
        redis_client.setex(
            _SIGNUP_REDIS_KEY.format(email=payload.email),
            _SIGNUP_TTL_SECONDS,
            code_hashed,
        )
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Service temporairement indisponible : {e}")

    _debug_log_otp("SIGNUP_REQUEST", payload.email, verification_code)

    # Envoie l'email (synchrone — propager erreur si KO)
    html_content = get_html_template(payload.prenom, verification_code)
    sent = send_email(
        payload.email,
        "Vérification de votre compte SmartFind",
        html_content,
    )
    if not sent:
        raise HTTPException(
            status_code=502,
            detail="L'email de vérification n'a pas pu être envoyé. Réessayez dans quelques instants.",
        )

    return {"message": "Code de vérification envoyé. Saisissez-le pour finaliser la création du compte."}


@router.post("/signup/confirm", response_model=schemas.UserResponse)
@limiter.limit("10/minute", key_func=ip_and_email_key)
def signup_confirm(
    request: Request,
    payload: schemas.SignupConfirmRequest,
    db: Session = Depends(get_db),
):
    """Étape 2 : vérifie l'OTP et crée le compte si OK.

    Si l'OTP est invalide / expiré → 400. Aucun compte créé.
    Si l'OTP est valide → compte créé avec est_verifie=True (email prouvé)
    et status='pending' (en attente approbation admin).
    """
    request.state.rl_email = payload.email
    validate_password(payload.password)

    # Re-check email pas déjà utilisé (cas race condition)
    existing = db.query(models.Utilisateur).filter(
        models.Utilisateur.email == payload.email
    ).first()
    if existing and existing.est_verifie:
        raise HTTPException(status_code=400, detail="Email déjà utilisé")

    # Récupère le hash OTP depuis Redis
    try:
        from data.redis_client import redis_client
        cached = redis_client.get(_SIGNUP_REDIS_KEY.format(email=payload.email))
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Service temporairement indisponible : {e}")

    if not cached:
        raise HTTPException(
            status_code=400,
            detail="Code expiré ou inexistant — recommence la demande de code.",
        )
    cached_hash = cached.decode() if isinstance(cached, bytes) else cached

    if not verify_otp(payload.code, cached_hash):
        raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

    # OTP valide → on consomme la clé Redis (single-use)
    try:
        from data.redis_client import redis_client
        redis_client.delete(_SIGNUP_REDIS_KEY.format(email=payload.email))
    except Exception:
        pass

    # Création du compte en BDD : email prouvé (est_verifie=True),
    # mais pending tant que l'admin n'a pas approuvé
    hashed_pw = auth.get_password_hash(payload.password)
    try:
        if existing:
            # Compte non-vérifié pré-existant (cas legacy) → on upsert
            existing.nom = payload.nom
            existing.prenom = payload.prenom
            existing.hashed_password = hashed_pw
            existing.est_verifie = True
            existing.code_verification = None
            existing.otp_expires_at = None
            existing.otp_attempts = 0
            existing.status = "pending"
            existing.vu_par_admin = False
            existing.created_by_admin = False
            db.commit()
            db.refresh(existing)
            publish_user_event("signup_pending", existing.id_utilisateur, {
                "nom": existing.nom, "prenom": existing.prenom, "email": existing.email,
            })
            return existing
        new_user = models.Utilisateur(
            email=payload.email,
            hashed_password=hashed_pw,
            nom=payload.nom,
            prenom=payload.prenom,
            est_verifie=True,         # email prouvé via OTP Redis
            code_verification=None,
            otp_expires_at=None,
            otp_attempts=0,
            status="pending",         # attend approbation admin
            vu_par_admin=False,       # déclenche badge admin
            created_by_admin=False,
        )
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        publish_user_event("signup_pending", new_user.id_utilisateur, {
            "nom": new_user.nom, "prenom": new_user.prenom, "email": new_user.email,
        })
        return new_user
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Email déjà utilisé")


@router.post("/signup", response_model=schemas.UserResponse)
@limiter.limit("3/minute", key_func=ip_and_email_key)
def create_user(
    request: Request,
    user: schemas.UserCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    # Attache l'email à l'état de la requête pour le key_func compound
    request.state.rl_email = user.email

    # Validation du mot de passe en tout premier
    validate_password(user.password)

    verification_code = generate_otp()
    code_hashed = hash_otp(verification_code)
    expiration = datetime.utcnow() + timedelta(minutes=OTP_TTL_MINUTES)
    hashed_pw = auth.get_password_hash(user.password)

    existing_user = db.query(models.Utilisateur).filter(models.Utilisateur.email == user.email).first()

    if existing_user and existing_user.est_verifie:
        raise HTTPException(status_code=400, detail="Email déjà utilisé")

    try:
        if existing_user:
            # Compte existant non-vérifié → upsert + nouveau code
            existing_user.nom = user.nom
            existing_user.prenom = user.prenom
            existing_user.hashed_password = hashed_pw
            existing_user.code_verification = code_hashed
            existing_user.otp_expires_at = expiration
            existing_user.otp_attempts = 0
            db.commit()
            db.refresh(existing_user)
            target_user = existing_user
        else:
            new_user = models.Utilisateur(
                email=user.email,
                hashed_password=hashed_pw,
                nom=user.nom,
                prenom=user.prenom,
                est_verifie=False,
                code_verification=code_hashed,
                otp_expires_at=expiration,
                otp_attempts=0,
                status="pending",
                created_by_admin=False,
            )
            db.add(new_user)
            db.commit()
            db.refresh(new_user)
            target_user = new_user
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Email déjà utilisé")

    _debug_log_otp("SIGNUP", target_user.email, verification_code)

    # Envoi synchrone : avec SendGrid l'API répond en ~200 ms et on peut
    # propager une vraie erreur au client si l'email ne part pas.
    html_content = get_html_template(target_user.prenom, verification_code)
    sent = send_email(
        target_user.email,
        "Vérification de votre compte SmartFind",
        html_content,
    )
    if not sent:
        raise HTTPException(
            status_code=502,
            detail="L'email de vérification n'a pas pu être envoyé. Réessayez dans quelques instants.",
        )

    return target_user

@router.post("/resend-otp")
@limiter.limit("3/minute", key_func=ip_and_email_key)
def resend_otp(
    request: Request,
    req: schemas.ResendOTPRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Renvoie un nouveau code — réponse générique anti-énumération."""
    request.state.rl_email = req.email

    # Budget cumulatif : impossible de bypass la limite /verify-email
    # en spammant /resend-otp pour reset otp_attempts
    check_daily_failure_budget(req.email)

    user = db.query(models.Utilisateur).filter(models.Utilisateur.email == req.email).first()

    # Ne révèle jamais si l'email existe ou si le compte est déjà vérifié
    if user and not user.est_verifie:
        verification_code = generate_otp()
        user.code_verification = hash_otp(verification_code)
        user.otp_expires_at = datetime.utcnow() + timedelta(minutes=OTP_TTL_MINUTES)
        user.otp_attempts = 0
        db.commit()

        _debug_log_otp("RESEND", user.email, verification_code)

        html_content = get_html_template(user.prenom, verification_code)
        background_tasks.add_task(
            send_email,
            user.email,
            "Nouveau code de vérification SmartFind",
            html_content,
        )

    return {"message": GENERIC_EMAIL_SENT_MSG}

@router.post("/forgot-password")
@limiter.limit("3/minute", key_func=ip_and_email_key)
def forgot_password(
    request: Request,
    req: schemas.ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    request.state.rl_email = req.email
    check_daily_failure_budget(req.email)

    user = db.query(models.Utilisateur).filter(models.Utilisateur.email == req.email).first()
    if user:
        code = generate_otp()
        user.code_verification = hash_otp(code)
        user.otp_expires_at = datetime.utcnow() + timedelta(minutes=OTP_TTL_MINUTES)
        user.otp_attempts = 0
        db.commit()

        _debug_log_otp("RESET", user.email, code)

        html_content = get_html_template(user.prenom, code, is_reset=True)
        background_tasks.add_task(
            send_email,
            req.email,
            "Réinitialisation de votre mot de passe",
            html_content,
        )

    return {"message": GENERIC_EMAIL_SENT_MSG}

@router.post("/reset-password")
@limiter.limit("5/minute", key_func=ip_and_email_key)
def reset_password(
    request: Request,
    req: schemas.ResetPasswordRequest,
    db: Session = Depends(get_db),
):
    request.state.rl_email = req.email

    # Validation du mot de passe d'abord (erreur légitime à renvoyer)
    validate_password(req.new_password)

    check_daily_failure_budget(req.email)

    user = db.query(models.Utilisateur).filter(models.Utilisateur.email == req.email).first()

    # Anti-enum : même message pour user inexistant / code mauvais / code expiré
    if not user or not verify_otp(req.code, user.code_verification):
        increment_daily_failures(req.email)
        raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

    if user.otp_expires_at and datetime.utcnow() > user.otp_expires_at:
        increment_daily_failures(req.email)
        raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

    user.hashed_password = auth.get_password_hash(req.new_password)
    user.code_verification = None
    user.otp_expires_at = None
    user.otp_attempts = 0
    db.commit()
    reset_daily_failures(req.email)
    return {"message": "Mot de passe réinitialisé avec succès"}

@router.post("/verify-email")
@limiter.limit("10/minute", key_func=ip_and_email_key)
def verify_email(
    request: Request,
    req: schemas.VerifyEmailRequest,
    db: Session = Depends(get_db),
):
    """
    Vérifie un OTP. Réponse générique anti-énumération :
    ne révèle pas si l'email existe, est déjà vérifié, ou si c'est le code
    qui est mauvais. Un seul succès possible.
    """
    request.state.rl_email = req.email

    # Budget cumulatif 24h — persiste malgré /resend-otp
    check_daily_failure_budget(req.email)

    user = db.query(models.Utilisateur).filter(models.Utilisateur.email == req.email).first()

    # Tous les cas d'échec renvoient le même message générique
    if not user or user.est_verifie or user.otp_attempts >= OTP_MAX_ATTEMPTS:
        increment_daily_failures(req.email)
        raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

    if user.otp_expires_at and datetime.utcnow() > user.otp_expires_at:
        increment_daily_failures(req.email)
        raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

    if not verify_otp(req.code, user.code_verification):
        user.otp_attempts += 1
        db.commit()
        increment_daily_failures(req.email)
        raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

    user.est_verifie = True
    user.code_verification = None
    user.otp_expires_at = None
    user.otp_attempts = 0
    # user.vu_par_admin reste False (par défaut) pour déclencher le badge admin

    db.commit()
    reset_daily_failures(req.email)


    return {"message": "Compte vérifié avec succès"}

@router.post("/login", response_model=schemas.Token)
def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    print(f"🔑 Tentative de connexion pour : '{form_data.username}'")
    # Robust Admin Check (Case-insensitive + Stripped)
    clean_username = form_data.username.strip().lower()
    clean_password = form_data.password.strip()

    if (
        ADMIN_PASSWORD
        and clean_username == ADMIN_EMAIL
        and hmac.compare_digest(clean_password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))
    ):
        # Cybersécurité : détection d'une connexion admin depuis une IP inhabituelle.
        try:
            client_ip = request.client.host if request.client else ""
            ip_det = sec.check_admin_ip(client_ip)
            if ip_det.get("detected"):
                db.add(models.Alerte(
                    message=f"[SECURITY] admin_unusual_ip — {ip_det.get('details', {})}",
                    niveau="Critical",
                    source="Security",
                    id_objet=None,
                ))
                db.commit()
        except Exception as e:
            db.rollback()
            print(f"⚠️ Alerte sécurité admin ignorée (problème BDD) : {e}")

        access_token = auth.create_access_token(data={"sub": "admin@smartfind.com"})
        return {"access_token": access_token, "token_type": "bearer"}

    # Standard User Login
    user = db.query(models.Utilisateur).filter(models.Utilisateur.email == form_data.username).first()
    if not user or not auth.verify_password(form_data.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Identifiants incorrects")

    if not user.est_verifie:
        raise HTTPException(
            status_code=403,
            detail="Email non vérifié. Consultez votre boîte mail pour le code de vérification."
        )

    if user.status == "pending":
        raise HTTPException(
            status_code=403,
            detail="Votre compte est en attente d'approbation par un administrateur."
        )
        
    if user.status == "refused":
        raise HTTPException(
            status_code=403,
            detail="La création de votre compte a été refusée par l'administrateur."
        )
        
    if user.status == "disabled":
        raise HTTPException(
            status_code=403,
            detail="Votre compte a été désactivé."
        )

    access_token = auth.create_access_token(data={"sub": user.email})

    return {"access_token": access_token, "token_type": "bearer"}


    access_token = auth.create_access_token(data={"sub": user.email})

    return {"access_token": access_token, "token_type": "bearer"}


@router.get("/users/me", response_model=schemas.UserResponse)
async def read_users_me(current_user: models.Utilisateur = Depends(auth.get_current_user)):
    """
    Renvoie les infos de l'utilisateur connecté.
    Nécessite un token valide.
    """
    return current_user

def _is_admin_user(user: models.Utilisateur) -> bool:
    """L'admin synthétique (id=0, email hardcodé) ne doit jamais modifier ses
    propres infos : il n'existe pas en BDD et n'a pas de boîte mail SmartFind."""
    return getattr(user, "id_utilisateur", 0) == 0 or user.email == "admin@smartfind.com"


@router.post("/users/me/password/request-otp")
@limiter.limit("3/minute")
def request_password_change_otp(
    request: Request,
    req: schemas.RequestPasswordOTPRequest,
    background_tasks: BackgroundTasks,
    current_user: models.Utilisateur = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """
    Étape 1 du changement de mot de passe : envoie un OTP par email.

    Sécurité :
      - JWT obligatoire (l'utilisateur doit être connecté).
      - `current_password` exigé pour empêcher qu'un JWT volé déclenche
        des envois d'emails non sollicités.
      - L'admin synthétique est rejeté (pas de mail, pas de modif possible).
      - Rate-limit 3/min par IP en plus du quota Brevo.
    """
    if _is_admin_user(current_user):
        raise HTTPException(status_code=403, detail="L'administrateur ne peut pas modifier ses informations.")

    if not auth.verify_password(req.current_password, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Mot de passe actuel incorrect")

    request.state.rl_email = current_user.email
    check_daily_failure_budget(current_user.email)

    code = generate_otp()
    current_user.code_verification = hash_otp(code)
    current_user.otp_expires_at = datetime.utcnow() + timedelta(minutes=OTP_TTL_MINUTES)
    current_user.otp_attempts = 0
    db.commit()

    _debug_log_otp("PASSWORD_CHANGE", current_user.email, code)

    html_content = get_html_template(current_user.prenom, code, is_change=True)
    sent = send_email(
        current_user.email,
        "Confirmation de changement de mot de passe SmartFind",
        html_content,
    )
    if not sent:
        # On invalide le code généré pour ne pas laisser un OTP orphelin sans
        # email correspondant (cohérence stricte avec ce que l'utilisateur a reçu).
        current_user.code_verification = None
        current_user.otp_expires_at = None
        db.commit()
        raise HTTPException(
            status_code=502,
            detail="L'email de vérification n'a pas pu être envoyé. Réessayez dans quelques instants.",
        )

    return {"message": "Code envoyé. Consultez votre boîte mail."}


@router.put("/users/me", response_model=schemas.UserResponse)
def update_profile(
    user_update: schemas.UserUpdate,
    current_user: models.Utilisateur = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    # Verrou admin : le compte synthétique (id=0) n'a pas de ligne en BDD,
    # toute mutation cracherait à `db.commit()`. On préfère un 403 clair.
    if _is_admin_user(current_user):
        raise HTTPException(status_code=403, detail="L'administrateur ne peut pas modifier ses informations.")

    if user_update.nom:
        current_user.nom = user_update.nom
    if user_update.prenom:
        current_user.prenom = user_update.prenom

    if user_update.password:
        if not user_update.current_password:
            raise HTTPException(status_code=400, detail="Mot de passe actuel requis")
        if not auth.verify_password(user_update.current_password, current_user.hashed_password):
            raise HTTPException(status_code=400, detail="Mot de passe actuel incorrect")
        validate_password(user_update.password)

        # Vérification OTP — l'utilisateur doit prouver qu'il contrôle l'email
        # avant qu'un nouveau hash de mot de passe soit posé.
        if not user_update.code:
            raise HTTPException(status_code=400, detail="Code de vérification requis")

        check_daily_failure_budget(current_user.email)

        if current_user.otp_expires_at and datetime.utcnow() > current_user.otp_expires_at:
            increment_daily_failures(current_user.email)
            raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

        if current_user.otp_attempts >= OTP_MAX_ATTEMPTS:
            increment_daily_failures(current_user.email)
            raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

        if not verify_otp(user_update.code, current_user.code_verification):
            current_user.otp_attempts = (current_user.otp_attempts or 0) + 1
            db.commit()
            increment_daily_failures(current_user.email)
            raise HTTPException(status_code=400, detail=GENERIC_INVALID_CODE_MSG)

        # Code valide → applique le nouveau mot de passe et purge l'OTP.
        current_user.hashed_password = auth.get_password_hash(user_update.password)
        current_user.code_verification = None
        current_user.otp_expires_at = None
        current_user.otp_attempts = 0
        reset_daily_failures(current_user.email)

    db.commit()
    db.refresh(current_user)
    return current_user

@router.get("/users/me/history", response_model=List[schemas.HistoriqueResponse])
def get_history(current_user: models.Utilisateur = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    return db.query(models.Historique)\
        .filter(models.Historique.id_utilisateur == current_user.id_utilisateur)\
        .order_by(models.Historique.date_his.desc())\
        .all()


@router.delete("/users/me/history/{historique_id}")
def delete_history_item(
    historique_id: int,
    current_user: models.Utilisateur = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    item = (
        db.query(models.Historique)
        .filter(
            models.Historique.id_historique == historique_id,
            models.Historique.id_utilisateur == current_user.id_utilisateur,
        )
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Entrée d'historique introuvable")
    db.delete(item)
    db.commit()
    return {"message": "Entrée supprimée"}


@router.get("/users/me/recommendations", response_model=List[schemas.ObjetResponse])
def get_recommendations(
    limit: int = 4,
    current_user: models.Utilisateur = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """
    Top objets personnalisés : on agrège les 50 dernières requêtes de
    l'utilisateur et on compte combien de fois chaque objet matche
    (ILIKE sur nom_model / type_objet / nom_marque). Les plus fréquents
    sortent en tête. Zéro ML, aucun id_objet stocké en historique requis.
    """
    limit = max(1, min(limit, 12))

    if getattr(current_user, "id_utilisateur", 0) == 0:
        return []

    recent = (
        db.query(models.Historique.requete_search)
        .filter(
            models.Historique.id_utilisateur == current_user.id_utilisateur,
            models.Historique.requete_search.isnot(None),
            func.length(models.Historique.requete_search) > 0,
        )
        .order_by(models.Historique.date_his.desc())
        .limit(50)
        .all()
    )
    if not recent:
        return []

    tokens_seen = []
    for (q,) in recent:
        for tok in str(q).lower().split():
            tok = tok.strip()
            if len(tok) >= 3 and tok not in tokens_seen:
                tokens_seen.append(tok)
        if len(tokens_seen) >= 40:
            break
    if not tokens_seen:
        return []

    counts = Counter()
    for tok in tokens_seen:
        like = f"%{tok}%"
        matches = (
            db.query(models.Objet.id_objet)
            .filter(
                or_(
                    func.lower(models.Objet.nom_model).like(like),
                    func.lower(models.Objet.type_objet).like(like),
                    func.lower(models.Objet.nom_marque).like(like),
                )
            )
            .all()
        )
        for (oid,) in matches:
            counts[oid] += 1

    if not counts:
        return []

    top_ids = [oid for oid, _ in counts.most_common(limit)]
    objets = (
        db.query(models.Objet)
        .filter(models.Objet.id_objet.in_(top_ids))
        .all()
    )
    order = {oid: idx for idx, oid in enumerate(top_ids)}
    objets.sort(key=lambda o: order.get(o.id_objet, 999))
    if not auth.is_admin(current_user):
        return [public_objet(o) for o in objets]
    return objets

# --- ADMIN USER MANAGEMENT ---

_ADMIN_PASSWORD_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*"
_EMAIL_BASIC_REGEX = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _admin_create_user_core(
    db: Session,
    *,
    email: str,
    nom: str,
    prenom: str,
    background_tasks: BackgroundTasks | None,
) -> models.Utilisateur:
    """
    Cœur métier de la création de compte par l'admin.

    Utilisé par :
      - POST /admin/users               (création unitaire via formulaire)
      - POST /admin/users/upload        (création en masse via Excel)

    Effets :
      1. génère un mot de passe temporaire fort (12 chars, mix maj/min/digits/symboles)
      2. hash bcrypt + insertion en BDD avec status="active", est_verifie=True,
         created_by_admin=True (donc bypass du flux OTP signup)
      3. envoie l'email avec les identifiants en background si fourni

    Lève HTTPException(400) si email déjà utilisé ou champs invalides.
    """
    email_norm = (email or "").strip().lower()
    nom_norm = (nom or "").strip()
    prenom_norm = (prenom or "").strip()

    if not email_norm or not _EMAIL_BASIC_REGEX.match(email_norm):
        raise HTTPException(status_code=400, detail="Email invalide")
    if not nom_norm:
        raise HTTPException(status_code=400, detail="Nom requis")
    if not prenom_norm:
        raise HTTPException(status_code=400, detail="Prénom requis")

    existing = db.query(models.Utilisateur).filter(models.Utilisateur.email == email_norm).first()
    if existing:
        raise HTTPException(status_code=400, detail="Email déjà utilisé")

    temp_password = "".join(secrets.choice(_ADMIN_PASSWORD_ALPHABET) for _ in range(12))
    hashed_pw = auth.get_password_hash(temp_password)

    new_user = models.Utilisateur(
        email=email_norm,
        hashed_password=hashed_pw,
        nom=nom_norm,
        prenom=prenom_norm,
        est_verifie=True,        # Admin created → bypass de la vérification email
        status="active",
        created_by_admin=True,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    html_content = f"""
    <html>
        <body>
            <h2>Bienvenue sur SmartFind</h2>
            <p>Bonjour {new_user.prenom} {new_user.nom},</p>
            <p>Un compte administrateur a été créé pour vous.</p>
            <p>Vos identifiants de connexion :</p>
            <ul>
                <li><strong>Email :</strong> {new_user.email}</li>
                <li><strong>Mot de passe temporaire :</strong> {temp_password}</li>
            </ul>
            <p>Vous pouvez vous connecter et changer ce mot de passe à tout moment via la page "Mot de passe oublié".</p>
        </body>
    </html>
    """

    captured_email = new_user.email

    def _send_admin_creation_email():
        brevo = _get_brevo_client()
        if not brevo:
            return
        send_smtp_email = sib_api_v3_sdk.SendSmtpEmail(
            to=[{"email": captured_email}],
            sender={"email": EMAIL_FROM, "name": EMAIL_FROM_NAME},
            subject="Vos accès SmartFind",
            html_content=html_content
        )
        try:
            brevo.send_transac_email(send_smtp_email)
        except Exception as e:
            print(f"Failed to send admin creation email: {e}")

    if background_tasks is not None:
        background_tasks.add_task(_send_admin_creation_email)
    else:
        # Pas de BackgroundTasks (ex. import en masse) → envoi immédiat best-effort.
        _send_admin_creation_email()

    return new_user


@router.post("/admin/users", response_model=schemas.UserResponse)
def admin_create_user(
    request: Request,
    user_data: schemas.AdminUserCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    admin: models.Utilisateur = Depends(auth.get_current_admin)
):
    return _admin_create_user_core(
        db,
        email=user_data.email,
        nom=user_data.nom,
        prenom=user_data.prenom,
        background_tasks=background_tasks,
    )


# ──────────────────────────────────────────────────────────────────
#  Import en masse via fichier Excel (.xlsx)
# ──────────────────────────────────────────────────────────────────

# Mapping insensible à la casse / accents pour identifier les colonnes attendues
# dans la feuille Excel. L'ordre des colonnes n'est pas imposé.
_EXCEL_HEADER_ALIASES = {
    "nom":    {"nom", "name", "lastname", "last name", "last_name"},
    "prenom": {"prenom", "prénom", "firstname", "first name", "first_name", "given name"},
    "email":  {"email", "e-mail", "mail", "courriel", "adresse email", "adresse e-mail"},
}


def _normalize_header(value) -> str:
    s = str(value or "").strip().lower()
    # Retire les accents simples français pour matcher "prénom" vs "prenom"
    return (s.replace("é", "e").replace("è", "e").replace("ê", "e")
             .replace("à", "a").replace("â", "a").replace("ô", "o"))


def _detect_columns(header_row) -> dict:
    """Mappe nom canonique → index de colonne dans la feuille."""
    mapping = {}
    for idx, cell in enumerate(header_row):
        norm = _normalize_header(cell)
        for canonical, aliases in _EXCEL_HEADER_ALIASES.items():
            if norm in aliases and canonical not in mapping:
                mapping[canonical] = idx
                break
    return mapping


@router.get("/admin/users/template")
def download_user_import_template(
    admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """
    Télécharge un modèle .xlsx vide avec les en-têtes Nom / Prenom / Email +
    une ligne d'exemple. Utilisé par le bouton « Télécharger le modèle ».
    """
    try:
        from openpyxl import Workbook
    except ImportError:
        raise HTTPException(status_code=500, detail="openpyxl non installé sur le serveur")

    wb = Workbook()
    ws = wb.active
    ws.title = "Utilisateurs"
    ws.append(["Nom", "Prenom", "Email"])
    ws.append(["Dupont", "Jean", "jean.dupont@example.com"])
    for col_letter, width in [("A", 20), ("B", 20), ("C", 35)]:
        ws.column_dimensions[col_letter].width = width

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="smartfind_users_template.xlsx"'},
    )


@router.post("/admin/users/upload")
async def admin_upload_users(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: models.Utilisateur = Depends(auth.get_current_admin),
):
    """
    Import en masse de comptes utilisateurs depuis un fichier .xlsx.

    Format attendu — première ligne = en-têtes (ordre libre, casse libre) :
        Nom | Prenom | Email

    Comportement :
      - chaque ligne valide → appel de `_admin_create_user_core` (même logique
        que la création unitaire / formulaire admin)
      - chaque ligne invalide → enregistrée dans `errors` mais N'INTERROMPT PAS
        le traitement des lignes suivantes
      - emails dupliqués au sein du fichier → la première gagne, les suivantes
        sont reportées comme « Email déjà utilisé »

    Réponse JSON :
        {
            "created": int,
            "errors": [{"row": int, "email": str|null, "error": str}],
            "total_rows": int
        }
    """
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise HTTPException(status_code=500, detail="openpyxl non installé sur le serveur")

    filename = (file.filename or "").lower()
    if not filename.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Seuls les fichiers .xlsx sont acceptés")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Fichier vide")

    try:
        wb = load_workbook(BytesIO(content), data_only=True, read_only=True)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Fichier Excel illisible : {e}")

    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)

    try:
        header_row = next(rows_iter)
    except StopIteration:
        raise HTTPException(status_code=400, detail="Fichier sans en-tête")

    cols = _detect_columns(header_row)
    missing = [c for c in ("nom", "prenom", "email") if c not in cols]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Colonnes manquantes : {', '.join(missing)} (attendu : Nom, Prenom, Email)",
        )

    created = 0
    errors: list[dict] = []
    total_rows = 0

    for row_offset, row in enumerate(rows_iter, start=2):  # ligne Excel 1 = en-tête
        # Ligne entièrement vide → on saute sans la compter
        if all((cell is None or str(cell).strip() == "") for cell in row):
            continue
        total_rows += 1

        def _cell(idx):
            return row[idx] if idx is not None and idx < len(row) else None

        nom_val = _cell(cols.get("nom"))
        prenom_val = _cell(cols.get("prenom"))
        email_val = _cell(cols.get("email"))
        email_str = str(email_val).strip().lower() if email_val is not None else None

        try:
            _admin_create_user_core(
                db,
                email=str(email_val or ""),
                nom=str(nom_val or ""),
                prenom=str(prenom_val or ""),
                background_tasks=None,
            )
            created += 1
        except HTTPException as he:
            errors.append({"row": row_offset, "email": email_str, "error": he.detail})
            db.rollback()
        except Exception as e:
            errors.append({"row": row_offset, "email": email_str, "error": f"Erreur inattendue : {e}"})
            db.rollback()

    return {"created": created, "errors": errors, "total_rows": total_rows}


@router.get("/admin/users/pending", response_model=List[schemas.UserResponse])
def get_pending_users(
    db: Session = Depends(get_db),
    admin: models.Utilisateur = Depends(auth.get_current_admin)
):
    users = db.query(models.Utilisateur).filter(models.Utilisateur.status == "pending").all()
    return users


@router.put("/admin/users/{user_id}/approve", response_model=schemas.UserResponse)
def approve_user(
    user_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    admin: models.Utilisateur = Depends(auth.get_current_admin)
):
    user = db.query(models.Utilisateur).filter(models.Utilisateur.id_utilisateur == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Utilisateur non trouvé")
        
    user.status = "active"
    db.commit()
    db.refresh(user)
    
    # Send approval email
    html_content = f"""
    <html>
        <body>
            <h2>Compte approuvé !</h2>
            <p>Bonjour {user.prenom} {user.nom},</p>
            <p>Votre compte sur SmartFind a été approuvé par un administrateur.</p>
            <p>Vous pouvez désormais vous connecter.</p>
        </body>
    </html>
    """
    
    def _send_approval_email():
        brevo = _get_brevo_client()
        if not brevo:
            return
        send_smtp_email = sib_api_v3_sdk.SendSmtpEmail(
            to=[{"email": user.email}],
            sender={"email": EMAIL_FROM, "name": EMAIL_FROM_NAME},
            subject="Votre compte SmartFind est activé",
            html_content=html_content
        )
        try:
            brevo.send_transac_email(send_smtp_email)
        except Exception as e:
            print(f"Failed to send approval email: {e}")

    background_tasks.add_task(_send_approval_email)

    publish_user_event("approved", user.id_utilisateur, {
        "nom": user.nom, "prenom": user.prenom, "email": user.email,
    })
    return user


@router.put("/admin/users/{user_id}/refuse")
def refuse_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: models.Utilisateur = Depends(auth.get_current_admin)
):
    user = db.query(models.Utilisateur).filter(models.Utilisateur.id_utilisateur == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Utilisateur non trouvé")
        
    user_email = user.email
    user_prenom = user.prenom
    
    # Envoi de l'email de refus
    try:
        html_content = f"""
        <html>
            <body style="font-family: Arial, sans-serif; line-height: 1.6; color: #333;">
                <div style="max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e2e8f0; border-radius: 12px;">
                    <h2 style="color: #ef4444;">Demande d'inscription refusée</h2>
                    <p>Bonjour {user_prenom},</p>
                    <p>Nous vous informons que votre demande d'inscription sur la plateforme <strong>SmartFind</strong> a été examinée par nos administrateurs et n'a pas été retenue pour le moment.</p>
                    <p>Vos données personnelles ont été supprimées de notre système conformément à notre politique de confidentialité.</p>
                    <hr style="border: 0; border-top: 1px solid #eee; margin: 20px 0;">
                    <p style="font-size: 0.8rem; color: #64748b;">L'équipe SmartFind System</p>
                </div>
            </body>
        </html>
        """
        send_email(user_email, "Mise à jour de votre demande SmartFind", html_content)
    except Exception as e:
        print(f"⚠️ Erreur envoi email refus: {e}")

    # Suppression du compte
    deleted_id = user.id_utilisateur
    db.delete(user)
    db.commit()

    publish_user_event("rejected", deleted_id, {"email": user_email})
    return {"message": "Utilisateur refusé et supprimé avec succès"}


@router.put("/admin/users/{user_id}/disable", response_model=schemas.UserResponse)
def disable_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: models.Utilisateur = Depends(auth.get_current_admin)
):
    user = db.query(models.Utilisateur).filter(models.Utilisateur.id_utilisateur == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Utilisateur non trouvé")
        
    user.status = "disabled"
    db.commit()
    db.refresh(user)
    return user

