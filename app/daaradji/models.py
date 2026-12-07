"""Modèle de données opérationnel de DARRAJII-XAMXAM (README §10.1 : PostgreSQL, source de vérité).

Conventions :
- identifiants texte préfixés, lisibles dans les journaux ;
- montants en Numeric(14, 2) XOF ;
- dates naïves en UTC, heures de cours en heure locale de Dakar (UTC+0, sans changement d'heure) ;
- aucune suppression physique des données métier : archivage, changement d'état ou écriture compensatoire ;
- les tarifs, commissions et rémunérations sont figés sur chaque inscription et chaque séance (règle 10) ;
- les résultats pédagogiques et les parcours sont historisés (règles 12 et 13) ;
- les noms de fichiers d'origine ne servent jamais de chemin de stockage ; les documents privés n'ont pas d'URL
  publique permanente (README §14).
Les tables de la comptabilité (service indépendant) sont dans ``accounting/models.py``.
"""
from decimal import Decimal

from sqlalchemy import (JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .utils import new_id, utcnow

MONEY = Numeric(14, 2)
ZERO = Decimal("0")


def pk(prefix):
    return mapped_column(String(32), primary_key=True, default=lambda: new_id(prefix))


def created():
    return mapped_column(DateTime, default=utcnow, nullable=False)


def updated():
    return mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


def fk(target, nullable=True, index=True):
    return mapped_column(String(32), ForeignKey(target), nullable=nullable, index=index)


# =========================================================================== identité et comptes (§2, §9)
class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = pk("u_")
    email: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    email_verified_at = mapped_column(DateTime, nullable=True)
    pseudo: Mapped[str | None] = mapped_column(String(40), unique=True, nullable=True)  # nom d'utilisateur
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # learner | parent | tutor | institution | training_center ; vide = exploitation seule
    role: Mapped[str] = mapped_column(String(16), default="learner", index=True)
    # email_pending | profile_incomplete | active | suspended | deactivated
    state: Mapped[str] = mapped_column(String(24), default="email_pending", index=True)
    state_reason: Mapped[str] = mapped_column(Text, default="")
    is_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    # Compte de l'administrateur système « dashwood » : créé au bootstrap, protégé, invisible (socle/sysaccount).
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    first_name: Mapped[str] = mapped_column(String(80), default="")
    last_name: Mapped[str] = mapped_column(String(80), default="")
    phone: Mapped[str] = mapped_column(String(30), default="")  # jamais publié automatiquement (§6)
    phone_verified_at = mapped_column(DateTime, nullable=True)
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)  # thème sombre, notifications…
    created_at = created()
    updated_at = updated()
    last_seen_at = mapped_column(DateTime, nullable=True)
    language: Mapped[str] = mapped_column(String(5), default="fr")  # readme_cons §33
    timezone: Mapped[str] = mapped_column(String(40), default="Africa/Dakar")

    roles = relationship("RoleAssignment", back_populates="user", foreign_keys="RoleAssignment.user_id",
                         lazy="selectin")
    profile = relationship("Profile", back_populates="user", uselist=False, lazy="selectin")

    @property
    def display_name(self):
        name = f"{self.first_name} {self.last_name}".strip()
        from .socle import sysaccount
        return sysaccount.display_name(self, name or self.pseudo or self.email.split("@")[0])

    @property
    def is_pro(self):
        return self.role in ("tutor", "institution", "training_center")

    @property
    def is_tutor(self):
        return self.role == "tutor"


class Profile(Base):
    """Profil de la personne (apprenant adulte, parent, enseignant). Pour un enseignant, la partie publique est
    l'instantané validé ``public`` ; les modifications sensibles repassent en vérification."""
    __tablename__ = "profiles"
    __table_args__ = (UniqueConstraint("user_id", name="uq_profile_user"),)
    id: Mapped[str] = pk("prf_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    photo_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    region: Mapped[str] = mapped_column(String(40), default="", index=True)
    departement: Mapped[str] = mapped_column(String(60), default="", index=True)
    commune: Mapped[str] = mapped_column(String(80), default="", index=True)
    quartier: Mapped[str] = mapped_column(String(120), default="")
    postal_code: Mapped[str] = mapped_column(String(8), default="")
    # enseignant
    tutor_kind: Mapped[str] = mapped_column(String(20), default="")  # active_teacher | retired | student | …
    headline: Mapped[str] = mapped_column(String(160), default="")
    bio: Mapped[str] = mapped_column(Text, default="")
    methods: Mapped[str] = mapped_column(Text, default="")  # méthodes pédagogiques
    experience_years: Mapped[int] = mapped_column(Integer, default=0)
    specialty: Mapped[str] = mapped_column(String(40), default="", index=True)  # matière principale
    subjects: Mapped[list] = mapped_column(JSON, default=list)  # codes de matières
    cycles: Mapped[list] = mapped_column(JSON, default=list)  # elementary | middle | high | university | …
    classes: Mapped[list] = mapped_column(JSON, default=list)  # classes couvertes (vide = tout le cycle)
    zones: Mapped[list] = mapped_column(JSON, default=list)  # départements où l'enseignant se déplace
    formulas: Mapped[list] = mapped_column(JSON, default=list)  # formules proposées (group, inperson, online…)
    languages: Mapped[list] = mapped_column(JSON, default=list)  # langues d'enseignement
    travel_note: Mapped[str] = mapped_column(String(255), default="")
    # not_submitted | pending | in_review | approved | rejected | suspended (§8.1)
    verification_status: Mapped[str] = mapped_column(String(14), default="not_submitted", index=True)
    verification_note: Mapped[str] = mapped_column(String(255), default="")
    payout_method: Mapped[str] = mapped_column(String(8), default="")  # wave | om | free
    payout_phone: Mapped[str] = mapped_column(String(20), default="")
    completion: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    validated_version: Mapped[int] = mapped_column(Integer, default=0)
    validation_status: Mapped[str] = mapped_column(String(12), default="none")
    public: Mapped[dict] = mapped_column(JSON, default=dict)
    rating_avg: Mapped[float] = mapped_column(Float, default=0)
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    views: Mapped[int] = mapped_column(Integer, default=0)
    created_at = created()
    updated_at = updated()
    user = relationship("User", back_populates="profile")


class Learner(Base):
    """Apprenant suivi sur la plateforme. Un mineur est rattaché à un responsable légal (§2.1, §8.3) ; il peut
    n'avoir aucun compte (géré par le parent) ou un compte personnel aux droits restreints."""
    __tablename__ = "learners"
    id: Mapped[str] = pk("lrn_")
    user_id: Mapped[str | None] = fk("users.id")  # compte personnel de l'apprenant, s'il en a un
    guardian_id: Mapped[str | None] = fk("users.id")  # parent / responsable légal
    first_name: Mapped[str] = mapped_column(String(80))
    last_name: Mapped[str] = mapped_column(String(80), default="")
    birth_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_minor: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    cycle: Mapped[str] = mapped_column(String(16), default="", index=True)
    class_code: Mapped[str] = mapped_column(String(16), default="", index=True)
    series: Mapped[str] = mapped_column(String(16), default="")
    needs: Mapped[list] = mapped_column(JSON, default=list)  # matières à renforcer, la première est prioritaire
    goal: Mapped[str] = mapped_column(String(10), default="")  # retard | notes | examen | avance
    need_note: Mapped[str] = mapped_column(String(255), default="")
    region: Mapped[str] = mapped_column(String(40), default="", index=True)
    departement: Mapped[str] = mapped_column(String(60), default="", index=True)
    commune: Mapped[str] = mapped_column(String(80), default="", index=True)
    quartier: Mapped[str] = mapped_column(String(120), default="")
    postal_code: Mapped[str] = mapped_column(String(8), default="")
    needs_visible: Mapped[bool] = mapped_column(Boolean, default=True)  # demande visible des enseignants
    guardian_consent_at = mapped_column(DateTime, nullable=True)
    # Mineur inscrit seul : email du responsable invité (lien d'acceptation à usage unique, hachage seul conservé).
    guardian_invite_email: Mapped[str] = mapped_column(String(160), default="")
    guardian_invite_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    guardian_invite_expires = mapped_column(DateTime, nullable=True)
    restrictions: Mapped[dict] = mapped_column(JSON, default=dict)  # {"messaging": false, …}
    status: Mapped[str] = mapped_column(String(10), default="active", index=True)  # active | archived
    created_at = created()
    updated_at = updated()

    @property
    def display_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def public_name(self):
        """Prénom + initiale : seul affichage hors des personnes autorisées (§6)."""
        return f"{self.first_name} {self.last_name[:1] + '.' if self.last_name else ''}".strip()


class Consent(Base):
    """Consentements horodatés (§14) : conditions, confidentialité, autorisation parentale, photo."""
    __tablename__ = "consents"
    id: Mapped[str] = pk("cns_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    learner_id: Mapped[str | None] = fk("learners.id")
    kind: Mapped[str] = mapped_column(String(16))  # terms | privacy | guardian | photo | communications
    version: Mapped[str] = mapped_column(String(16), default="1")
    granted: Mapped[bool] = mapped_column(Boolean, default=True)
    origin_hash: Mapped[str] = mapped_column(String(64), default="")  # empreinte de l'adresse IP, jamais en clair
    created_at = created()


class UserRestriction(Base):
    """Restrictions de compte (§8.3) : messagerie, réservations, classe virtuelle ou totale."""
    __tablename__ = "user_restrictions"
    id: Mapped[str] = pk("rst_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    kind: Mapped[str] = mapped_column(String(12))  # messaging | booking | classroom | all
    reason: Mapped[str] = mapped_column(String(255))
    until = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by_id: Mapped[str | None] = fk("users.id")
    created_at = created()


class Incident(Base):
    """Historique des incidents (§8.3), notamment ceux qui concernent des mineurs."""
    __tablename__ = "incidents"
    id: Mapped[str] = pk("inc_")
    number: Mapped[str] = mapped_column(String(24), unique=True)
    report_id: Mapped[str | None] = fk("reports.id")
    user_id: Mapped[str | None] = fk("users.id")  # personne mise en cause
    learner_id: Mapped[str | None] = fk("learners.id")  # apprenant concerné
    kind: Mapped[str] = mapped_column(String(20))  # inappropriate_behavior | safety | fraud | other
    severity: Mapped[str] = mapped_column(String(8), default="medium")  # low | medium | high | critical
    description: Mapped[str] = mapped_column(Text)
    actions: Mapped[list] = mapped_column(JSON, default=list)  # [{at, by, action, note}]
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)  # open | closed
    created_by_id: Mapped[str | None] = fk("users.id")
    created_at = created()
    updated_at = updated()


# =========================================================================== enseignants (§2.3, §8.1)
class TutorDocument(Base):
    """Justificatifs privés (pièce d'identité, diplômes…) : jamais d'URL publique, purge après décision."""
    __tablename__ = "tutor_documents"
    id: Mapped[str] = pk("tdc_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    kind: Mapped[str] = mapped_column(String(12))  # identity | diploma | attestation | experience | other
    file_key: Mapped[str | None] = mapped_column(String(255), nullable=True)  # None après purge
    original_name: Mapped[str] = mapped_column(String(160), default="")
    mime: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)  # pending | approved | rejected
    note: Mapped[str] = mapped_column(String(255), default="")
    reviewed_by_id: Mapped[str | None] = fk("users.id")
    reviewed_at = mapped_column(DateTime, nullable=True)
    purge_after = mapped_column(DateTime, nullable=True, index=True)
    created_at = created()


class Qualification(Base):
    __tablename__ = "qualifications"
    id: Mapped[str] = pk("qlf_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    title: Mapped[str] = mapped_column(String(160))
    institution: Mapped[str] = mapped_column(String(160), default="")
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    document_id: Mapped[str | None] = fk("tutor_documents.id")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at = created()


class TutorExperience(Base):
    __tablename__ = "tutor_experiences"
    id: Mapped[str] = pk("txp_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    title: Mapped[str] = mapped_column(String(160))
    organization: Mapped[str] = mapped_column(String(160), default="")
    start_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    created_at = created()


class AvailabilityRule(Base):
    """Disponibilités hebdomadaires (grille jours × créneaux) ; règle 7."""
    __tablename__ = "availability_rules"
    __table_args__ = (UniqueConstraint("tutor_id", "weekday", "start", name="uq_availability"),)
    id: Mapped[str] = pk("avl_")
    tutor_id: Mapped[str] = fk("users.id", nullable=False)
    weekday: Mapped[int] = mapped_column(Integer)  # 0 = lundi
    start: Mapped[str] = mapped_column(String(5))  # HH:MM
    end: Mapped[str] = mapped_column(String(5))


# =========================================================================== référentiel pédagogique (§3.8)
class CurriculumVersion(Base):
    __tablename__ = "curriculum_versions"
    id: Mapped[str] = pk("crv_")
    number: Mapped[int] = mapped_column(Integer, unique=True)
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)  # draft | published | archived
    note: Mapped[str] = mapped_column(String(255), default="")
    created_by_id: Mapped[str | None] = fk("users.id")
    published_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class CurriculumNode(Base):
    """Système → cycle → niveau → classe → série → matière → chapitre → leçon → compétence → objectif.
    Les nœuds d'une version publiée ne changent plus : une évolution passe par une nouvelle version."""
    __tablename__ = "curriculum_nodes"
    __table_args__ = (UniqueConstraint("version_id", "kind", "code", "parent_id", name="uq_curriculum_node"),)
    id: Mapped[str] = pk("crn_")
    version_id: Mapped[str] = fk("curriculum_versions.id", nullable=False)
    parent_id: Mapped[str | None] = fk("curriculum_nodes.id")
    kind: Mapped[str] = mapped_column(String(10), index=True)
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # icône, examen, couleur…
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SkillPrerequisite(Base):
    __tablename__ = "skill_prerequisites"
    __table_args__ = (UniqueConstraint("skill_id", "prerequisite_id", name="uq_skill_prereq"),)
    id: Mapped[str] = pk("spr_")
    version_id: Mapped[str] = fk("curriculum_versions.id", nullable=False)
    skill_id: Mapped[str] = fk("curriculum_nodes.id", nullable=False)
    prerequisite_id: Mapped[str] = fk("curriculum_nodes.id", nullable=False)


# =========================================================================== formules et tarifs (§7)
class Formula(Base):
    """Grille tarifaire : prix payé, rémunération de l'enseignant, durée, rythme, effectif maximal.
    Commission de la plateforme = prix − rémunération. Les valeurs sont figées sur chaque inscription."""
    __tablename__ = "formulas"
    id: Mapped[str] = pk("fml_")
    code: Mapped[str] = mapped_column(String(20), unique=True)
    label: Mapped[str] = mapped_column(String(80))
    short: Mapped[str] = mapped_column(String(30), default="")
    icon: Mapped[str] = mapped_column(String(8), default="")
    color: Mapped[str] = mapped_column(String(9), default="#1E88E5")
    kind: Mapped[str] = mapped_column(String(10), default="individual")  # individual | group
    delivery: Mapped[str] = mapped_column(String(10), default="online")  # online | inperson | any
    price: Mapped[Decimal] = mapped_column(MONEY)  # par apprenant et par séance
    tutor_earn: Mapped[Decimal] = mapped_column(MONEY)  # par apprenant et par séance
    minutes: Mapped[int] = mapped_column(Integer, default=90)
    per_week: Mapped[int] = mapped_column(Integer, default=1)
    max_learners: Mapped[int] = mapped_column(Integer, default=1)
    note: Mapped[str] = mapped_column(String(120), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at = updated()


class Plan(Base):
    """Abonnements professionnels (§7.5) : fonctionnalités supplémentaires pour les enseignants."""
    __tablename__ = "plans"
    id: Mapped[str] = pk("pln_")
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(60))
    audience: Mapped[str] = mapped_column(String(12), default="tutor")  # tutor | institution
    price_month: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    max_groups: Mapped[int | None] = mapped_column(Integer, nullable=True)
    featured: Mapped[bool] = mapped_column(Boolean, default=False)  # mis en avant dans la recherche
    description: Mapped[str] = mapped_column(Text, default="")
    rank: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ProSubscription(Base):
    __tablename__ = "pro_subscriptions"
    id: Mapped[str] = pk("sub_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    plan_id: Mapped[str] = fk("plans.id", nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="active", index=True)  # active | pending | ended
    starts_at = mapped_column(DateTime, default=utcnow)
    ends_at = mapped_column(DateTime, nullable=True)
    created_at = created()
    plan = relationship("Plan", lazy="joined")


# =========================================================================== établissements et centres (§2.4, §2.5)
class Institution(Base):
    __tablename__ = "institutions"
    id: Mapped[str] = pk("ins_")
    kind: Mapped[str] = mapped_column(String(16), index=True)  # school | training_center
    owner_id: Mapped[str] = fk("users.id", nullable=False)
    slug: Mapped[str] = mapped_column(String(90), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    cycles: Mapped[list] = mapped_column(JSON, default=list)
    programs_text: Mapped[str] = mapped_column(Text, default="")  # présentation des programmes
    region: Mapped[str] = mapped_column(String(40), default="", index=True)
    departement: Mapped[str] = mapped_column(String(60), default="")
    commune: Mapped[str] = mapped_column(String(80), default="")
    quartier: Mapped[str] = mapped_column(String(120), default="")
    postal_code: Mapped[str] = mapped_column(String(8), default="")
    address: Mapped[str] = mapped_column(String(255), default="")
    phone: Mapped[str] = mapped_column(String(30), default="")  # jamais publié automatiquement
    logo_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)  # draft | pending | active | suspended
    version: Mapped[int] = mapped_column(Integer, default=1)
    validated_version: Mapped[int] = mapped_column(Integer, default=0)
    validation_status: Mapped[str] = mapped_column(String(12), default="none")
    public: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at = created()
    updated_at = updated()


class InstitutionMember(Base):
    __tablename__ = "institution_members"
    __table_args__ = (UniqueConstraint("institution_id", "user_id", name="uq_institution_member"),)
    id: Mapped[str] = pk("imb_")
    institution_id: Mapped[str] = fk("institutions.id", nullable=False)
    user_id: Mapped[str] = fk("users.id", nullable=False)
    role: Mapped[str] = mapped_column(String(12))  # admin | coordinator | teacher | finance
    status: Mapped[str] = mapped_column(String(10), default="invited", index=True)  # invited | active | revoked
    invited_by_id: Mapped[str | None] = fk("users.id")
    created_at = created()

    institution = relationship("Institution", lazy="joined")
    user = relationship("User", foreign_keys=[user_id], lazy="joined")


class Offering(Base):
    """Programme, formation, stage intensif ou soutien proposé par un établissement ou un enseignant (§7.5)."""
    __tablename__ = "offerings"
    id: Mapped[str] = pk("off_")
    institution_id: Mapped[str | None] = fk("institutions.id")
    tutor_id: Mapped[str | None] = fk("users.id")  # enseignant responsable
    kind: Mapped[str] = mapped_column(String(14), index=True)  # program | training | intensive | exam_prep | support
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(String(40), default="", index=True)
    cycle: Mapped[str] = mapped_column(String(16), default="", index=True)
    class_code: Mapped[str] = mapped_column(String(16), default="")
    start_date = mapped_column(Date, nullable=True)
    end_date = mapped_column(Date, nullable=True)
    days: Mapped[list] = mapped_column(JSON, default=list)
    time: Mapped[str] = mapped_column(String(5), default="")
    minutes: Mapped[int] = mapped_column(Integer, default=120)
    mode: Mapped[str] = mapped_column(String(10), default="inperson")  # online | inperson
    place: Mapped[str] = mapped_column(String(160), default="")
    capacity: Mapped[int] = mapped_column(Integer, default=20)
    price: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)  # prix total par apprenant
    commission_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("15"))  # % plateforme
    certification: Mapped[bool] = mapped_column(Boolean, default=False)
    group_id: Mapped[str | None] = fk("tutor_groups.id")
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)  # draft | published | closed
    created_at = created()
    updated_at = updated()


class JobPosting(Base):
    __tablename__ = "job_postings"
    id: Mapped[str] = pk("job_")
    institution_id: Mapped[str] = fk("institutions.id", nullable=False)
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    subjects: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(8), default="open", index=True)  # open | closed
    created_at = created()

    institution = relationship("Institution", lazy="joined")


class JobApplication(Base):
    __tablename__ = "job_applications"
    __table_args__ = (UniqueConstraint("job_id", "tutor_id", name="uq_job_application"),)
    id: Mapped[str] = pk("jap_")
    job_id: Mapped[str] = fk("job_postings.id", nullable=False)
    tutor_id: Mapped[str] = fk("users.id", nullable=False)
    message: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="sent", index=True)  # sent | accepted | declined
    created_at = created()

    job = relationship("JobPosting", lazy="joined")
    tutor = relationship("User", lazy="joined")


class Announcement(Base):
    __tablename__ = "announcements"
    id: Mapped[str] = pk("anc_")
    institution_id: Mapped[str | None] = fk("institutions.id")
    tutor_id: Mapped[str | None] = fk("users.id")
    group_id: Mapped[str | None] = fk("tutor_groups.id")
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    created_by_id: Mapped[str] = fk("users.id", nullable=False)
    created_at = created()


# =========================================================================== cours : groupes, inscriptions, séances (§4.2, §4.5)
class TutorGroup(Base):
    """Groupe d'apprenants (5 au plus pour la formule « groupe ») animé par un enseignant."""
    __tablename__ = "tutor_groups"
    id: Mapped[str] = pk("grp_")
    tutor_id: Mapped[str] = fk("users.id", nullable=False)
    institution_id: Mapped[str | None] = fk("institutions.id")
    name: Mapped[str] = mapped_column(String(120))
    formula_code: Mapped[str] = mapped_column(String(20), default="group")
    subject: Mapped[str] = mapped_column(String(40), index=True)
    cycle: Mapped[str] = mapped_column(String(16), default="", index=True)
    class_code: Mapped[str] = mapped_column(String(16), default="", index=True)
    days: Mapped[list] = mapped_column(JSON, default=list)  # jours de la semaine (0 = lundi)
    time: Mapped[str] = mapped_column(String(5))
    minutes: Mapped[int] = mapped_column(Integer, default=120)
    mode: Mapped[str] = mapped_column(String(10), default="online")  # online | inperson
    region: Mapped[str] = mapped_column(String(40), default="", index=True)
    departement: Mapped[str] = mapped_column(String(60), default="")
    commune: Mapped[str] = mapped_column(String(80), default="")
    place: Mapped[str] = mapped_column(String(160), default="")  # lieu précis, communiqué aux inscrits
    capacity: Mapped[int] = mapped_column(Integer, default=5)
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)  # open | closed | archived
    created_at = created()
    updated_at = updated()


class Enrollment(Base):
    """Inscription d'un apprenant à une formule (cours individuel, groupe ou programme) pour N semaines."""
    __tablename__ = "enrollments"
    id: Mapped[str] = pk("enr_")
    number: Mapped[str] = mapped_column(String(24), unique=True)
    learner_id: Mapped[str] = fk("learners.id", nullable=False)
    payer_id: Mapped[str] = fk("users.id", nullable=False)  # parent ou apprenant majeur
    tutor_id: Mapped[str | None] = fk("users.id")
    institution_id: Mapped[str | None] = fk("institutions.id")
    group_id: Mapped[str | None] = fk("tutor_groups.id")
    offering_id: Mapped[str | None] = fk("offerings.id")
    formula_code: Mapped[str] = mapped_column(String(20), default="")
    subject: Mapped[str] = mapped_column(String(40), default="", index=True)
    class_code: Mapped[str] = mapped_column(String(16), default="")
    objective: Mapped[str] = mapped_column(String(255), default="")
    days: Mapped[list] = mapped_column(JSON, default=list)
    time: Mapped[str] = mapped_column(String(5), default="")
    minutes: Mapped[int] = mapped_column(Integer, default=90)
    mode: Mapped[str] = mapped_column(String(10), default="online")
    address: Mapped[str] = mapped_column(String(255), default="")  # cours à domicile : jamais public
    start_date = mapped_column(Date)
    weeks: Mapped[int] = mapped_column(Integer, default=4)
    sessions_total: Mapped[int] = mapped_column(Integer, default=0)
    sessions_paid: Mapped[int] = mapped_column(Integer, default=0)
    unit_price: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)  # figé à la réservation
    unit_tutor_earn: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    total_amount: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    # requested | awaiting_payment | active | completed | cancelled | rejected | expired
    status: Mapped[str] = mapped_column(String(18), default="requested", index=True)
    status_reason: Mapped[str] = mapped_column(String(255), default="")
    idempotency_key: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    accepted_at = mapped_column(DateTime, nullable=True)
    hold_until = mapped_column(DateTime, nullable=True)  # place réservée en attente de paiement
    created_at = created()
    updated_at = updated()
    # Jointure interne (apprenant obligatoire) : compatible avec SELECT … FOR UPDATE sur PostgreSQL.
    learner = relationship("Learner", lazy="joined", innerjoin=True)
    offering = relationship("Offering", lazy="select")  # chargement différé : pas de jointure externe sous FOR UPDATE


class Lesson(Base):
    __tablename__ = "lessons"
    id: Mapped[str] = pk("les_")
    number: Mapped[str] = mapped_column(String(24), unique=True)
    tutor_id: Mapped[str] = fk("users.id", nullable=False)
    group_id: Mapped[str | None] = fk("tutor_groups.id")
    enrollment_id: Mapped[str | None] = fk("enrollments.id")  # cours individuel
    offering_id: Mapped[str | None] = fk("offerings.id")
    formula_code: Mapped[str] = mapped_column(String(20), default="")
    subject: Mapped[str] = mapped_column(String(40), default="", index=True)
    class_code: Mapped[str] = mapped_column(String(16), default="")
    objective: Mapped[str] = mapped_column(String(255), default="")
    start_at = mapped_column(DateTime, index=True)
    end_at = mapped_column(DateTime)
    mode: Mapped[str] = mapped_column(String(10), default="online")
    place: Mapped[str] = mapped_column(String(255), default="")
    # pending | confirmed | in_progress | completed | cancelled | postponed | no_show | disputed
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    status_reason: Mapped[str] = mapped_column(String(255), default="")
    report: Mapped[dict] = mapped_column(JSON, default=dict)  # compte rendu pédagogique
    report_at = mapped_column(DateTime, nullable=True)
    replaced_by_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    room_open: Mapped[bool] = mapped_column(Boolean, default=False)  # classe virtuelle ouverte par l'enseignant
    created_at = created()
    updated_at = updated()
    participants = relationship("LessonParticipant", lazy="selectin")


class LessonParticipant(Base):
    __tablename__ = "lesson_participants"
    __table_args__ = (UniqueConstraint("lesson_id", "learner_id", name="uq_lesson_learner"),)
    id: Mapped[str] = pk("lpt_")
    lesson_id: Mapped[str] = fk("lessons.id", nullable=False)
    learner_id: Mapped[str] = fk("learners.id", nullable=False)
    enrollment_id: Mapped[str | None] = fk("enrollments.id")
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    attendance: Mapped[str] = mapped_column(String(8), default="unknown")  # unknown | present | absent | excused
    unit_price: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    tutor_earn: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    status: Mapped[str] = mapped_column(String(10), default="active")  # active | cancelled | moved


class LessonEvent(Base):
    __tablename__ = "lesson_events"
    id: Mapped[str] = pk("lev_")
    lesson_id: Mapped[str] = fk("lessons.id", nullable=False)
    from_status: Mapped[str] = mapped_column(String(12), default="")
    to_status: Mapped[str] = mapped_column(String(12))
    actor_id: Mapped[str | None] = fk("users.id")
    reason: Mapped[str] = mapped_column(String(255), default="")
    created_at = created()


# =========================================================================== paiements, commissions, portefeuille (§7)
class Payment(Base):
    """Paiement confirmé UNIQUEMENT côté serveur (webhook signé ou vérification humaine), jamais par le navigateur."""
    __tablename__ = "payments"
    id: Mapped[str] = pk("pay_")
    reference: Mapped[str] = mapped_column(String(24), unique=True)
    payer_id: Mapped[str] = fk("users.id", nullable=False)
    purpose: Mapped[str] = mapped_column(String(12), default="enrollment")  # enrollment | plan
    enrollment_id: Mapped[str | None] = fk("enrollments.id")
    subscription_id: Mapped[str | None] = fk("pro_subscriptions.id")
    sessions: Mapped[int] = mapped_column(Integer, default=0)  # séances couvertes
    amount: Mapped[Decimal] = mapped_column(MONEY)  # recalculé par le serveur, jamais fourni par le client
    currency: Mapped[str] = mapped_column(String(4), default="XOF")
    method: Mapped[str] = mapped_column(String(10))  # wave | om | free | card | transfer | sandbox
    provider: Mapped[str] = mapped_column(String(10))  # wave | paytech | transfer | sandbox
    payer_phone: Mapped[str] = mapped_column(String(20), default="")
    provider_session_id: Mapped[str] = mapped_column(String(120), default="")
    provider_reference: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    redirect_url: Mapped[str] = mapped_column(String(500), default="")
    # pending | succeeded | failed | expired | cancelled | refunded | partially_refunded
    status: Mapped[str] = mapped_column(String(18), default="pending", index=True)
    failure_reason: Mapped[str] = mapped_column(String(255), default="")
    commission: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    tutor_share: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    provider_fee: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    refunded_amount: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    receipt_number: Mapped[str | None] = mapped_column(String(24), unique=True, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    confirmation_source: Mapped[str] = mapped_column(String(10), default="")  # webhook | staff | sandbox
    confirmed_by_id: Mapped[str | None] = fk("users.id")
    confirmed_at = mapped_column(DateTime, nullable=True)
    expires_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class WebhookEvent(Base):
    """Notifications reçues des opérateurs : anti-rejeu (clé unique) et trace."""
    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("provider", "event_key", name="uq_webhook_event"),)
    id: Mapped[str] = pk("whk_")
    provider: Mapped[str] = mapped_column(String(10))
    event_key: Mapped[str] = mapped_column(String(128))
    payment_reference: Mapped[str] = mapped_column(String(24), default="", index=True)
    outcome: Mapped[str] = mapped_column(String(20), default="")
    created_at = created()


class Refund(Base):
    __tablename__ = "refunds"
    id: Mapped[str] = pk("rfd_")
    number: Mapped[str] = mapped_column(String(24), unique=True)
    payment_id: Mapped[str] = fk("payments.id", nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    sessions: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(10), default="requested", index=True)  # requested | done | rejected
    requested_by_id: Mapped[str] = fk("users.id", nullable=False)
    approved_by_id: Mapped[str | None] = fk("users.id")  # autre personne que le demandeur
    created_at = created()
    decided_at = mapped_column(DateTime, nullable=True)


class EarningEntry(Base):
    """Revenus des enseignants et établissements : en attente tant que la séance n'est pas réalisée,
    disponibles ensuite ; les retraits et annulations sont des écritures négatives."""
    __tablename__ = "earning_entries"
    id: Mapped[str] = pk("ear_")
    beneficiary_id: Mapped[str] = fk("users.id", nullable=False)
    institution_id: Mapped[str | None] = fk("institutions.id")
    kind: Mapped[str] = mapped_column(String(14))  # lesson | reversal | payout | payout_cancel | adjustment
    participant_id: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)  # une fois par séance
    payout_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)  # pending | available | void
    label: Mapped[str] = mapped_column(String(160), default="")
    available_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class Payout(Base):
    """Demande de retrait vers Wave / Orange Money / Free Money, validée par la finance."""
    __tablename__ = "payouts"
    id: Mapped[str] = pk("pyo_")
    reference: Mapped[str] = mapped_column(String(24), unique=True)
    user_id: Mapped[str] = fk("users.id", nullable=False)
    institution_id: Mapped[str | None] = fk("institutions.id")
    amount: Mapped[Decimal] = mapped_column(MONEY)
    method: Mapped[str] = mapped_column(String(8))  # wave | om | free
    phone: Mapped[str] = mapped_column(String(20))
    # requested | approved | sent | failed | rejected
    status: Mapped[str] = mapped_column(String(10), default="requested", index=True)
    provider_reference: Mapped[str] = mapped_column(String(80), default="")
    note: Mapped[str] = mapped_column(String(255), default="")
    approved_by_id: Mapped[str | None] = fk("users.id")
    created_at = created()
    decided_at = mapped_column(DateTime, nullable=True)


class BusinessEntry(Base):
    """Opérations de gestion déclarées par un enseignant ou un établissement (cours hors plateforme, achats,
    charges) : alimentent sa propre comptabilité (modèle Y-Shops)."""
    __tablename__ = "business_entries"
    id: Mapped[str] = pk("bse_")
    number: Mapped[str] = mapped_column(String(24), unique=True)
    user_id: Mapped[str] = fk("users.id", nullable=False)
    scope_id: Mapped[str] = mapped_column(String(40), index=True)  # "user:<id>" ou "ins:<id>"
    kind: Mapped[str] = mapped_column(String(12))  # sale | purchase | expense | collection | settlement
    category: Mapped[str] = mapped_column(String(24), default="")
    label: Mapped[str] = mapped_column(String(160))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    method: Mapped[str] = mapped_column(String(14), default="cash")  # cash | wave | om | free | bank | credit
    resource_type: Mapped[str] = mapped_column(String(10), default="")
    resource_id: Mapped[str] = mapped_column(String(32), default="")
    reference: Mapped[str | None] = mapped_column(String(100), unique=True, nullable=True)
    created_at = created()


# =========================================================================== évaluations et suivi (§4.3, §5)
class Assessment(Base):
    __tablename__ = "assessments"
    id: Mapped[str] = pk("asm_")
    owner_id: Mapped[str] = fk("users.id", nullable=False)
    institution_id: Mapped[str | None] = fk("institutions.id")
    title: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(12), default="periodic")  # initial | periodic | quiz | exam_prep
    subject: Mapped[str] = mapped_column(String(40), default="", index=True)
    class_code: Mapped[str] = mapped_column(String(16), default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    time_limit_min: Mapped[int] = mapped_column(Integer, default=0)  # 0 = sans limite
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)  # draft | published | archived
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=False)  # à vérifier par l'enseignant (§13.4)
    created_at = created()
    updated_at = updated()
    questions = relationship("Question", order_by="Question.position", lazy="selectin")


class Question(Base):
    __tablename__ = "questions"
    id: Mapped[str] = pk("qst_")
    assessment_id: Mapped[str] = fk("assessments.id", nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0)
    # mcq | multi | short | numeric | essay | comprehension | dictation | practical
    qtype: Mapped[str] = mapped_column(String(14))
    prompt: Mapped[str] = mapped_column(Text)
    passage: Mapped[str] = mapped_column(Text, default="")  # texte de compréhension
    options: Mapped[list] = mapped_column(JSON, default=list)
    answer: Mapped[dict] = mapped_column(JSON, default=dict)  # jamais envoyé à l'apprenant
    points: Mapped[float] = mapped_column(Float, default=1)
    skills: Mapped[list] = mapped_column(JSON, default=list)  # nœuds « compétence » évalués
    explanation: Mapped[str] = mapped_column(Text, default="")


class AssessmentAssignment(Base):
    __tablename__ = "assessment_assignments"
    __table_args__ = (UniqueConstraint("assessment_id", "learner_id", "lesson_id", name="uq_assignment"),)
    id: Mapped[str] = pk("asg_")
    assessment_id: Mapped[str] = fk("assessments.id", nullable=False)
    learner_id: Mapped[str] = fk("learners.id", nullable=False)
    assigned_by_id: Mapped[str] = fk("users.id", nullable=False)
    lesson_id: Mapped[str | None] = fk("lessons.id")
    due_at = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="assigned", index=True)  # assigned | submitted | graded
    created_at = created()
    assessment = relationship("Assessment", lazy="joined")


class Attempt(Base):
    """Copie de l'apprenant : immuable une fois soumise ; une correction manuelle est tracée."""
    __tablename__ = "attempts"
    id: Mapped[str] = pk("att_")
    assignment_id: Mapped[str] = fk("assessment_assignments.id", nullable=False)
    learner_id: Mapped[str] = fk("learners.id", nullable=False)
    started_at = created()
    submitted_at = mapped_column(DateTime, nullable=True)
    deadline_at = mapped_column(DateTime, nullable=True)
    time_spent_s: Mapped[int] = mapped_column(Integer, default=0)
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    per_question: Mapped[dict] = mapped_column(JSON, default=dict)  # {qid: {score, max, correct, auto}}
    score: Mapped[float] = mapped_column(Float, default=0)
    max_score: Mapped[float] = mapped_column(Float, default=0)
    score_pct: Mapped[float] = mapped_column(Float, default=0)
    errors: Mapped[list] = mapped_column(JSON, default=list)
    skills_mastered: Mapped[list] = mapped_column(JSON, default=list)
    skills_difficult: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(12), default="in_progress", index=True)  # in_progress | submitted | graded
    needs_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    feedback: Mapped[str] = mapped_column(Text, default="")
    graded_by_id: Mapped[str | None] = fk("users.id")
    graded_at = mapped_column(DateTime, nullable=True)


class SkillMastery(Base):
    __tablename__ = "skill_mastery"
    __table_args__ = (UniqueConstraint("learner_id", "skill_id", name="uq_skill_mastery"),)
    id: Mapped[str] = pk("skm_")
    learner_id: Mapped[str] = fk("learners.id", nullable=False)
    skill_id: Mapped[str] = fk("curriculum_nodes.id", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    earned: Mapped[float] = mapped_column(Float, default=0)
    possible: Mapped[float] = mapped_column(Float, default=0)
    level: Mapped[float] = mapped_column(Float, default=0)  # 0..1, moyenne pondérée récente
    updated_at = updated()


class LearningPath(Base):
    __tablename__ = "learning_paths"
    id: Mapped[str] = pk("lpa_")
    learner_id: Mapped[str] = fk("learners.id", nullable=False)
    tutor_id: Mapped[str] = fk("users.id", nullable=False)
    title: Mapped[str] = mapped_column(String(160))
    general_objective: Mapped[str] = mapped_column(Text, default="")
    subjects: Mapped[list] = mapped_column(JSON, default=list)
    frequency: Mapped[str] = mapped_column(String(80), default="")
    estimated_weeks: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(10), default="active", index=True)  # active | paused | completed | archived
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at = created()
    updated_at = updated()
    goals = relationship("PathGoal", order_by="PathGoal.position", lazy="selectin")
    items = relationship("PathItem", order_by="PathItem.position", lazy="selectin")


class PathGoal(Base):
    __tablename__ = "path_goals"
    id: Mapped[str] = pk("lpg_")
    path_id: Mapped[str] = fk("learning_paths.id", nullable=False)
    title: Mapped[str] = mapped_column(String(200))
    skills: Mapped[list] = mapped_column(JSON, default=list)
    chapters: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(12), default="todo")  # todo | in_progress | reached
    target_date = mapped_column(Date, nullable=True)
    reached_at = mapped_column(DateTime, nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class PathItem(Base):
    __tablename__ = "path_items"
    id: Mapped[str] = pk("lpi_")
    path_id: Mapped[str] = fk("learning_paths.id", nullable=False)
    goal_id: Mapped[str | None] = fk("path_goals.id")
    kind: Mapped[str] = mapped_column(String(12))  # chapter | resource | assessment | exercise
    ref_id: Mapped[str] = mapped_column(String(32), default="")
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="todo")  # todo | done
    position: Mapped[int] = mapped_column(Integer, default=0)


class PathRevision(Base):
    __tablename__ = "path_revisions"
    __table_args__ = (UniqueConstraint("path_id", "version", name="uq_path_revision"),)
    id: Mapped[str] = pk("lpr_")
    path_id: Mapped[str] = fk("learning_paths.id", nullable=False)
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(String(255), default="")
    author_id: Mapped[str | None] = fk("users.id")
    created_at = created()


# =========================================================================== ressources (§4.7)
class Resource(Base):
    __tablename__ = "resources"
    id: Mapped[str] = pk("res_")
    owner_id: Mapped[str] = fk("users.id", nullable=False)
    institution_id: Mapped[str | None] = fk("institutions.id")
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    # pdf | sheet | exercise | correction | presentation | video | audio | annals | quiz
    kind: Mapped[str] = mapped_column(String(14), index=True)
    subject: Mapped[str] = mapped_column(String(40), default="", index=True)
    class_code: Mapped[str] = mapped_column(String(16), default="", index=True)
    file_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mime: Mapped[str] = mapped_column(String(80), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    pages: Mapped[list] = mapped_column(JSON, default=list)  # pages converties en images (annotation)
    # public | registered | group | my_learners | offering
    visibility: Mapped[str] = mapped_column(String(12), default="my_learners", index=True)
    group_id: Mapped[str | None] = fk("tutor_groups.id")
    offering_id: Mapped[str | None] = fk("offerings.id")
    status: Mapped[str] = mapped_column(String(10), default="published", index=True)  # published | hidden
    downloads: Mapped[int] = mapped_column(Integer, default=0)
    created_at = created()


# =========================================================================== classe virtuelle (§4.6)
class BoardOp(Base):
    """Opérations du tableau blanc partagé (traits, formes, textes, formules), rejouées dans l'ordre."""
    __tablename__ = "board_ops"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lesson_id: Mapped[str] = fk("lessons.id", nullable=False)
    page: Mapped[int] = mapped_column(Integer, default=1)
    author_id: Mapped[str] = fk("users.id", nullable=False)
    op: Mapped[dict] = mapped_column(JSON)
    created_at = created()


class ClassroomPage(Base):
    __tablename__ = "classroom_pages"
    __table_args__ = (UniqueConstraint("lesson_id", "number", name="uq_classroom_page"),)
    id: Mapped[str] = pk("cpg_")
    lesson_id: Mapped[str] = fk("lessons.id", nullable=False)
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(120), default="")
    background_key: Mapped[str | None] = mapped_column(String(255), nullable=True)  # page de document annotée
    resource_id: Mapped[str | None] = fk("resources.id")


class ClassroomMessage(Base):
    __tablename__ = "classroom_messages"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lesson_id: Mapped[str] = fk("lessons.id", nullable=False)
    sender_id: Mapped[str] = fk("users.id", nullable=False)
    content: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(10), default="text")  # text | system | document | quiz
    ref_id: Mapped[str] = mapped_column(String(32), default="")
    created_at = created()


class ClassroomPresence(Base):
    __tablename__ = "classroom_presence"
    __table_args__ = (UniqueConstraint("lesson_id", "user_id", name="uq_classroom_presence"),)
    id: Mapped[str] = pk("cpr_")
    lesson_id: Mapped[str] = fk("lessons.id", nullable=False)
    user_id: Mapped[str] = fk("users.id", nullable=False)
    role: Mapped[str] = mapped_column(String(10))  # host | learner | observer
    can_draw: Mapped[bool] = mapped_column(Boolean, default=False)
    can_chat: Mapped[bool] = mapped_column(Boolean, default=True)
    can_media: Mapped[bool] = mapped_column(Boolean, default=True)
    removed: Mapped[bool] = mapped_column(Boolean, default=False)
    joined_at = created()
    last_seen_at = mapped_column(DateTime, default=utcnow, index=True)


class SignalMessage(Base):
    """Signalisation WebRTC (offre, réponse, candidats ICE) relayée par le serveur, de courte durée."""
    __tablename__ = "signal_messages"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lesson_id: Mapped[str] = fk("lessons.id", nullable=False)
    from_user_id: Mapped[str] = fk("users.id", nullable=False)
    to_user_id: Mapped[str] = fk("users.id", nullable=False)
    kind: Mapped[str] = mapped_column(String(8))  # offer | answer | ice | bye
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at = created()


# =========================================================================== contenus et contact
class Page(Base):
    """Pages éditables par l'administration : FAQ, conditions, confidentialité, présentation…"""
    __tablename__ = "pages"
    id: Mapped[str] = pk("pag_")
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by_id: Mapped[str | None] = fk("users.id")
    updated_at = updated()


class ContactMessage(Base):
    __tablename__ = "contact_messages"
    id: Mapped[str] = pk("ctm_")
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(160))
    subject: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="new", index=True)  # new | handled
    handled_by_id: Mapped[str | None] = fk("users.id")
    created_at = created()


# =========================================================================== socle commun (identité, messagerie, validation, journaux)
class ActivationToken(Base):
    """Jetons à usage unique (vérification d'email, invitation, réinitialisation) — seul le hachage est stocké."""
    __tablename__ = "account_tokens"
    id: Mapped[str] = pk("tok_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    purpose: Mapped[str] = mapped_column(String(16))  # verify | activation | reset
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at = mapped_column(DateTime, nullable=False)
    used_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class LoginSession(Base):
    """Sessions (§6.6, §29.1 user_sessions) : expiration, révocation par l'utilisateur ou l'administration."""
    __tablename__ = "login_sessions"
    id: Mapped[str] = pk("ses_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    created_at = created()
    last_seen_at = mapped_column(DateTime, default=utcnow)
    revoked_at = mapped_column(DateTime, nullable=True)


class RoleAssignment(Base):
    """Rôle d'exploitation de la plateforme (admin, moderator, accountant, support) — distinct des rôles pro."""
    __tablename__ = "user_roles"
    id: Mapped[str] = pk("ra_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    role: Mapped[str] = mapped_column(String(24))
    scope_type: Mapped[str] = mapped_column(String(12), default="global")
    scope_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    granted_by_id: Mapped[str | None] = fk("users.id")
    expires_at = mapped_column(DateTime, nullable=True)  # rôle temporaire (readme_cons §21)
    created_at = created()
    user = relationship("User", back_populates="roles", foreign_keys=[user_id])


class SettingsVersion(Base):
    """Paramètres de la plateforme versionnés (règles de quota, facturation, modération, classement)."""
    __tablename__ = "settings_versions"
    id: Mapped[str] = pk("set_")
    version: Mapped[int] = mapped_column(Integer, unique=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(String(255), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_by_id: Mapped[str | None] = fk("users.id")
    created_at = created()


class RefEntry(Base):
    """Référentiels extensibles (§9.1) : catégories de véhicules, marques, modèles, catégories de pièces,
    spécialisations mécaniques, niveaux de formation… Modifiables par l'administration sans code."""
    __tablename__ = "referentials"
    __table_args__ = (UniqueConstraint("kind", "code", name="uq_ref_kind_code"),)
    id: Mapped[str] = pk("ref_")
    kind: Mapped[str] = mapped_column(String(24), index=True)
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    parent_code: Mapped[str] = mapped_column(String(60), default="", index=True)  # modèle → marque
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # ex. champs techniques d'une catégorie
    position: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class MediaFile(Base):
    __tablename__ = "media_files"
    id: Mapped[str] = pk("med_")
    owner_id: Mapped[str] = fk("users.id", nullable=False)
    storage_key: Mapped[str] = mapped_column(String(255), unique=True)
    original_filename: Mapped[str] = mapped_column(String(160), default="")
    mime_type: Mapped[str] = mapped_column(String(60))
    size: Mapped[int] = mapped_column(Integer)
    checksum: Mapped[str] = mapped_column(String(64), index=True)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    # public (photo d'annonce validée, boutique, profil) | private (pièce justificative)
    visibility: Mapped[str] = mapped_column(String(8), default="public")
    created_at = created()


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = pk("cnv_")
    # tutor | learner | enrollment | lesson | group | offering | institution | need | job | support
    context_type: Mapped[str] = mapped_column(String(12))
    context_id: Mapped[str] = mapped_column(String(32), index=True)
    subject: Mapped[str] = mapped_column(String(200), default="")
    created_by_id: Mapped[str] = fk("users.id", nullable=False)
    last_message_at = mapped_column(DateTime, default=utcnow, index=True)
    created_at = created()
    updated_at = updated()
    participants = relationship("ConversationParticipant", lazy="selectin")


class ConversationParticipant(Base):
    __tablename__ = "conversation_participants"
    __table_args__ = (UniqueConstraint("conversation_id", "user_id", name="uq_conv_user"),)
    id: Mapped[str] = pk("cpt_")
    conversation_id: Mapped[str] = fk("conversations.id", nullable=False)
    user_id: Mapped[str] = fk("users.id", nullable=False)
    joined_at = created()
    last_read_at = mapped_column(DateTime, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    blocked: Mapped[bool] = mapped_column(Boolean, default=False)  # l'autre partie ne peut plus écrire


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[str] = pk("msg_")
    conversation_id: Mapped[str] = fk("conversations.id", nullable=False)
    sender_id: Mapped[str] = fk("users.id", nullable=False)
    content: Mapped[str] = mapped_column(Text)
    message_type: Mapped[str] = mapped_column(String(10), default="text")  # text | system
    sent_at = mapped_column(DateTime, default=utcnow, index=True)
    edited_at = mapped_column(DateTime, nullable=True)
    deleted_at = mapped_column(DateTime, nullable=True)


class MessageRead(Base):
    __tablename__ = "message_reads"
    __table_args__ = (UniqueConstraint("message_id", "user_id", name="uq_msg_read"),)
    id: Mapped[str] = pk("mrd_")
    message_id: Mapped[str] = fk("messages.id", nullable=False)
    user_id: Mapped[str] = fk("users.id", nullable=False)
    read_at = created()


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (UniqueConstraint("author_id", "context_type", "context_id", name="uq_review_context"),)
    id: Mapped[str] = pk("rev_")
    author_id: Mapped[str] = fk("users.id", nullable=False)
    target_user_id: Mapped[str] = fk("users.id", nullable=False)
    service_type: Mapped[str] = mapped_column(String(14))  # tutor | institution
    context_type: Mapped[str] = mapped_column(String(12))  # enrollment | offering
    context_id: Mapped[str] = mapped_column(String(32))
    criteria: Mapped[dict] = mapped_column(JSON, default=dict)  # critères propres à l'activité (§18.2)
    rating: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(Text, default="")
    verification_status: Mapped[str] = mapped_column(String(10), default="verified")  # verified | unverified
    status: Mapped[str] = mapped_column(String(10), default="published", index=True)  # published | hidden
    moderation_note: Mapped[str] = mapped_column(String(255), default="")
    created_at = created()


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[str] = pk("rpt_")
    reporter_id: Mapped[str] = fk("users.id", nullable=False)
    # profile | institution | resource | message | review | behavior | classroom | offering
    target_type: Mapped[str] = mapped_column(String(12), index=True)
    target_id: Mapped[str] = mapped_column(String(32), index=True)
    reason: Mapped[str] = mapped_column(String(30))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)  # open | in_review | resolved | rejected
    resolution: Mapped[str] = mapped_column(Text, default="")
    handled_by_id: Mapped[str | None] = fk("users.id")
    handled_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class Favorite(Base):
    __tablename__ = "favorites"
    __table_args__ = (UniqueConstraint("user_id", "target_type", "target_id", name="uq_favorite"),)
    id: Mapped[str] = pk("fav_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    target_type: Mapped[str] = mapped_column(String(12))  # tutor | group | offering | institution | resource
    target_id: Mapped[str] = mapped_column(String(32), index=True)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)  # prix / disponibilité suivis (§23)
    created_at = created()


class EntityVersion(Base):
    __tablename__ = "entity_versions"
    __table_args__ = (UniqueConstraint("entity_type", "entity_id", "version_number", name="uq_entity_version"),)
    id: Mapped[str] = pk("evr_")
    entity_type: Mapped[str] = mapped_column(String(12))  # profile | institution | offering | resource | formula | page
    entity_id: Mapped[str] = mapped_column(String(32), index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    sensitive_change: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_id: Mapped[str | None] = fk("users.id")
    created_at = created()


class ValidationRequest(Base):
    __tablename__ = "validation_requests"
    id: Mapped[str] = pk("vrq_")
    request_id: Mapped[str] = mapped_column(String(40), unique=True)  # transmis à Y-GPU (idempotence)
    entity_type: Mapped[str] = mapped_column(String(12), index=True)
    entity_id: Mapped[str] = mapped_column(String(32), index=True)
    entity_version: Mapped[int] = mapped_column(Integer)
    owner_id: Mapped[str] = fk("users.id", nullable=False)
    operation: Mapped[str] = mapped_column(String(8), default="CREATE")  # CREATE | UPDATE
    # submitted | pending_gpu | analysis_completed | gpu_unavailable | dead_letter | stale | decided
    status: Mapped[str] = mapped_column(String(20), default="submitted", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at = mapped_column(DateTime, nullable=True, index=True)
    last_error: Mapped[str] = mapped_column(String(255), default="")
    engine: Mapped[str] = mapped_column(String(10), default="")  # ygpu | local
    # approved | rejected | review (décision métier de DARRAJII-XAMXAM, §19.7)
    decision: Mapped[str] = mapped_column(String(10), default="")
    decision_reason: Mapped[str] = mapped_column(String(255), default="")
    decided_by_id: Mapped[str | None] = fk("users.id")  # administrateur, le cas échéant
    settings_version: Mapped[int] = mapped_column(Integer, default=0)
    submitted_at = created()
    completed_at = mapped_column(DateTime, nullable=True)
    decided_at = mapped_column(DateTime, nullable=True)


class ValidationResult(Base):
    __tablename__ = "validation_results"
    id: Mapped[str] = pk("vrs_")
    validation_request_id: Mapped[str] = fk("validation_requests.id", nullable=False)
    coherence_status: Mapped[str] = mapped_column(String(12))  # COHERENT | PARTIAL | INCOHERENT | UNKNOWN
    findings: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column(Float, default=0)
    raw_result: Mapped[dict] = mapped_column(JSON, default=dict)
    model_version: Mapped[str] = mapped_column(String(60), default="")
    created_at = created()


class AIConversation(Base):
    __tablename__ = "ai_conversations"
    id: Mapped[str] = pk("aic_")
    user_id: Mapped[str | None] = fk("users.id")
    session_reference: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    title: Mapped[str] = mapped_column(String(120), default="Nouvelle conversation")
    status: Mapped[str] = mapped_column(String(10), default="open")  # open | closed
    context: Mapped[dict] = mapped_column(JSON, default=dict)  # derniers critères compris
    model: Mapped[str] = mapped_column(String(60), default="")
    created_at = created()
    updated_at = updated()


class AIMessage(Base):
    __tablename__ = "ai_messages"
    id: Mapped[str] = pk("aim_")
    conversation_id: Mapped[str] = fk("ai_conversations.id", nullable=False)
    role: Mapped[str] = mapped_column(String(10))  # user | assistant | system
    content: Mapped[str] = mapped_column(Text)
    results: Mapped[dict] = mapped_column(JSON, default=dict)  # résultats réels fournis par DARRAJII-XAMXAM
    engine: Mapped[str] = mapped_column(String(10), default="")
    created_at = created()


class DailyStat(Base):
    __tablename__ = "daily_stats"
    __table_args__ = (UniqueConstraint("owner_id", "subject_id", "day", "metric", name="uq_daily_stat"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(String(32), index=True)  # professionnel concerné ou "platform"
    subject_id: Mapped[str] = mapped_column(String(32), default="")  # boutique / annonce / ""
    day = mapped_column(Date, nullable=False)
    metric: Mapped[str] = mapped_column(String(24))
    value: Mapped[int] = mapped_column(Integer, default=0)


class SearchLog(Base):
    """Recherches (sans identité) : produits les plus recherchés, conversion recherche → demande (§28)."""
    __tablename__ = "search_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    domain: Mapped[str] = mapped_column(String(10), index=True)
    terms: Mapped[str] = mapped_column(String(160), default="")
    results: Mapped[int] = mapped_column(Integer, default=0)
    created_at = created()


class ApiRequestLog(Base):
    """Journal des appels entrants machine (webhooks, appareils locaux, Y-GPU). Aucun corps sensible."""
    __tablename__ = "api_request_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(40), index=True)
    client: Mapped[str] = mapped_column(String(40), default="")
    method: Mapped[str] = mapped_column(String(8))
    path: Mapped[str] = mapped_column(String(160))
    status_code: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at = created()


class ApiToken(Base):
    """Jeton d'accès à l'API REST /api/v1 (application mobile, intégrations) — révocable, haché."""
    __tablename__ = "api_tokens"
    id: Mapped[str] = pk("atk_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    name: Mapped[str] = mapped_column(String(80), default="")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at = mapped_column(DateTime, nullable=False)
    revoked_at = mapped_column(DateTime, nullable=True)
    last_used_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class Counter(Base):
    __tablename__ = "document_counters"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = pk("ntf_")
    user_id: Mapped[str] = fk("users.id", nullable=False)
    category: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(255), default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    dedup_key: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    read_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class MailQueue(Base):
    """Notifications email différées et réessayées (§21.3). Jamais de lien d'authentification ici :
    les liens de vérification et de réinitialisation sont envoyés immédiatement et jamais stockés en clair."""
    __tablename__ = "mail_queue"
    id: Mapped[str] = pk("mq_")
    to: Mapped[str] = mapped_column(String(160))
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(8), default="pending", index=True)  # pending | sent | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at = mapped_column(DateTime, default=utcnow)
    last_error: Mapped[str] = mapped_column(String(255), default="")
    created_at = created()


class AuditLog(Base):
    """Journal d'audit (§5.4, §29.15) — jamais de secret ni de mot de passe."""
    __tablename__ = "audit_logs"
    id: Mapped[str] = pk("aud_")
    actor_type: Mapped[str] = mapped_column(String(12), default="user")
    actor_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(60), index=True)
    resource_type: Mapped[str] = mapped_column(String(30))
    resource_id: Mapped[str] = mapped_column(String(32), default="", index=True)
    before: Mapped[dict] = mapped_column(JSON, default=dict)
    after: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(String(255), default="")
    correlation_id: Mapped[str] = mapped_column(String(40), default="")
    origin: Mapped[str] = mapped_column(String(80), default="")
    created_at = created()


class OutboxEvent(Base):
    """Transactional outbox : écrit dans la même transaction que l'opération métier."""
    __tablename__ = "outbox_events"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    event_type: Mapped[str] = mapped_column(String(60), index=True)
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    correlation_id: Mapped[str] = mapped_column(String(64), default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at = created()


class JobRun(Base):
    __tablename__ = "job_runs"
    id: Mapped[str] = pk("job_")
    job: Mapped[str] = mapped_column(String(60))
    key: Mapped[str] = mapped_column(String(80), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="running")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    started_at = created()
    finished_at = mapped_column(DateTime, nullable=True)


# =========================================================================== index composites
Index("ix_lessons_tutor_start", Lesson.tutor_id, Lesson.start_at)
Index("ix_lessons_group_start", Lesson.group_id, Lesson.start_at)
Index("ix_enrollments_payer_status", Enrollment.payer_id, Enrollment.status)
Index("ix_enrollments_tutor_status", Enrollment.tutor_id, Enrollment.status)
Index("ix_profiles_search", Profile.verification_status, Profile.region, Profile.departement)
Index("ix_board_ops_lesson", BoardOp.lesson_id, BoardOp.seq)
Index("ix_signal_to", SignalMessage.lesson_id, SignalMessage.to_user_id, SignalMessage.seq)
Index("ix_earnings_beneficiary", EarningEntry.beneficiary_id, EarningEntry.status)
