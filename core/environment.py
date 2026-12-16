"""Which kind of installation this is, and what that allows.

    DIFFPLANE_ENV=PRODUCTION     production: development features are off
    anything else, or unset      not production: development mode, e.g. STAGING or DEV

(PRODUCTION in any case. The retired short spelling is refused at start, never read as
development mode.)

Production has no development features. Anywhere else:

* unsigned approvals and deployment orders are accepted, so tests and fixtures can
  write them straight into the database (signing still happens when a key is set;
  REQUIRE_GOVERNANCE_SIGNATURES=true turns the check back on);
* the published development secrets and demo passwords are allowed, with a warning.

A production installation must therefore set DIFFPLANE_ENV=PRODUCTION; the Helm chart
does by default.

Flipping a production database into development mode for a moment, to slip an
unsigned deployment through, is refused: the database records every environment it
has run in (`installation_environments`, append-only), and once it has run as
production nothing else may start against it. See docs/TAMPER_EVIDENT_LEDGER.md.
"""

import logging
import os
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, text

from core import Base

logger = logging.getLogger(__name__)

PRODUCTION = "production"
PRODUCTION_VALUES = ("production",)
# A retired spelling of production. Refused rather than read as development mode, so an
# installation configured with it never starts without its production protections.
RETIRED_VALUES = {"prod": "PRODUCTION"}


class EnvironmentNotAllowed(RuntimeError):
    """The settings are not allowed in production, or for this database."""


class InstallationEnvironment(Base):
    """Every environment this database has been started in. Append-only (0020)."""
    __tablename__ = "installation_environments"

    id = Column(Integer, primary_key=True)
    environment = Column(String(20), nullable=False)
    recorded_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    hostname = Column(String(255), nullable=True)


def current() -> str:
    """"production" for DIFFPLANE_ENV=PRODUCTION; otherwise its value, or "development"."""
    raw = os.getenv("DIFFPLANE_ENV", "").strip().lower()
    if raw in PRODUCTION_VALUES:
        return PRODUCTION
    return raw[:20] or "development"


def is_production() -> bool:
    return current() == PRODUCTION


def dev_features() -> bool:
    """Whether the relaxations for non-production installations apply."""
    return not is_production()


def check_settings() -> None:
    """Refuse settings that would bring development features into production."""
    raw = os.getenv("DIFFPLANE_ENV", "").strip().lower()
    if raw in RETIRED_VALUES:
        raise EnvironmentNotAllowed(
            f"DIFFPLANE_ENV={os.getenv('DIFFPLANE_ENV', '').strip()} is no longer recognised: set "
            f"DIFFPLANE_ENV={RETIRED_VALUES[raw]}. Refusing to start rather than run without the "
            "production protections."
        )
    env = current()
    flag = os.getenv("REQUIRE_GOVERNANCE_SIGNATURES", "").strip().lower()
    if env == PRODUCTION and flag in ("0", "false", "no", "off"):
        raise EnvironmentNotAllowed(
            "REQUIRE_GOVERNANCE_SIGNATURES=false is a development feature and is refused in "
            "production: re-approve changes whose approvals predate signing instead"
        )


def lock(db) -> str:
    """Record this start's environment, refusing development features on a database
    that has ever run in production. Returns the environment."""
    env = current()
    postgres = db.get_bind().dialect.name == "postgresql"
    if not postgres and env != PRODUCTION:
        # Throwaway test databases (the plugin suites use SQLite, created after import).
        # Production always runs on Postgres; there this check must pass, or nothing starts.
        logger.warning("Not recording the installation environment on a %s database",
                       db.get_bind().dialect.name)
        return env
    if postgres:
        # Serialise concurrent starts (several replicas, a worker) on the same database.
        db.execute(text("SELECT pg_advisory_xact_lock(8474923)"))
    history = [row.environment for row in
               db.query(InstallationEnvironment).order_by(InstallationEnvironment.id).all()]
    if env != PRODUCTION and PRODUCTION in history:
        db.rollback()
        raise EnvironmentNotAllowed(
            f"This database has run in production; it cannot be started with DIFFPLANE_ENV={env}. "
            "Development features (unsigned approvals and deployments, published secrets) are "
            "never enabled on production data."
        )
    if not history or history[-1] != env:
        db.add(InstallationEnvironment(environment=env, recorded_at=datetime.utcnow(),
                                       hostname=os.getenv("HOSTNAME", "")[:255] or None))
        from audit_log import AuditAction, AuditLogger
        AuditLogger(db).log_success(
            actor="system", action=AuditAction.SYSTEM_ENVIRONMENT, actor_role="system",
            resource_type="installation", resource_id=env,
            details={"environment": env, "previous": history[-1] if history else None},
        )
        logger.warning("Installation environment recorded: %s (previously %s)",
                       env, history[-1] if history else "none")
    db.commit()
    return env
