"""Relations Daaradji projetées dans ArangoDB (pile de données Cons : PostgreSQL + ArangoDB + SeaweedFS).

PostgreSQL reste la source de vérité ; ArangoDB reçoit une **projection des relations** entre entités, réconciliée
par le worker (socle.graph). Elle peut être reconstruite à tout moment (`rebuild`). Seuls des identifiants et des
attributs non sensibles sont copiés : jamais d'e-mail, de téléphone, de nom de personne, de secret ni de montant
de paiement.
"""
from ..db import Session
from ..models import (
    Assessment, AssessmentAssignment, CurriculumNode, CurriculumVersion, Enrollment, Institution,
    InstitutionMember, Learner, LearningPath, Lesson, LessonParticipant, Offering,
    Plan, ProSubscription, Resource, SkillMastery, SkillPrerequisite, TutorGroup,
    User)
from ..socle import graph as g
from ..socle.graph import Edge as E, Vertex as V

GRAPH = "daaradji"

VERTICES = [
    V("users", User, ('role', 'state')),
    V("learners", Learner, ('cycle', 'class_code', 'series')),
    V("institutions", Institution, ('kind', 'slug', 'name', 'region', 'commune', 'status')),
    V("groups", TutorGroup, ('name', 'subject', 'class_code', 'mode', 'status')),
    V("offerings", Offering, ('kind', 'title', 'subject', 'class_code', 'mode', 'status')),
    V("enrollments", Enrollment, ('number', 'formula_code', 'subject', 'class_code', 'mode', 'start_date')),
    V("lessons", Lesson, ('number', 'subject', 'class_code', 'start_at', 'mode', 'status')),
    V("curricula", CurriculumVersion, ('number', 'status')),
    V("skills", CurriculumNode, ('kind', 'code', 'name', 'active')),
    V("resources", Resource, ('title', 'kind', 'subject', 'class_code', 'visibility', 'status')),
    V("assessments", Assessment, ('title', 'kind', 'subject', 'class_code', 'status')),
    V("paths", LearningPath, ('title', 'status')),
    V("plans", Plan, ('code', 'name', 'audience', 'active')),
]

EDGES = [
    E("is_user", Learner, "learners", "id", "users", "user_id", ()),
    E("guardian_of", Learner, "users", "guardian_id", "learners", "id", ()),
    E("owns", Institution, "users", "owner_id", "institutions", "id", ()),
    E("member_of", InstitutionMember, "users", "user_id", "institutions", "institution_id", ('role', 'status')),
    E("leads", TutorGroup, "users", "tutor_id", "groups", "id", ()),
    E("group_of", TutorGroup, "groups", "id", "institutions", "institution_id", ()),
    E("offers", Offering, "users", "tutor_id", "offerings", "id", ()),
    E("offering_of", Offering, "offerings", "id", "institutions", "institution_id", ()),
    E("enrolled_in", Enrollment, "learners", "learner_id", "enrollments", "id", ()),
    E("taught_by", Enrollment, "enrollments", "id", "users", "tutor_id", ()),
    E("enrollment_group", Enrollment, "enrollments", "id", "groups", "group_id", ()),
    E("enrollment_offering", Enrollment, "enrollments", "id", "offerings", "offering_id", ()),
    E("lesson_of", Lesson, "lessons", "id", "enrollments", "enrollment_id", ()),
    E("lesson_group", Lesson, "lessons", "id", "groups", "group_id", ()),
    E("attends", LessonParticipant, "learners", "learner_id", "lessons", "lesson_id", ('attendance', 'status')),
    E("in_curriculum", CurriculumNode, "skills", "id", "curricula", "version_id", ()),
    E("child_of", CurriculumNode, "skills", "id", "skills", "parent_id", ()),
    E("requires", SkillPrerequisite, "skills", "skill_id", "skills", "prerequisite_id", ()),
    E("masters", SkillMastery, "learners", "learner_id", "skills", "skill_id", ('level', 'attempts')),
    E("authored", Resource, "users", "owner_id", "resources", "id", ()),
    E("assigned", AssessmentAssignment, "assessments", "assessment_id", "learners", "learner_id", ('status',)),
    E("follows", LearningPath, "learners", "learner_id", "paths", "id", ()),
    E("subscribed", ProSubscription, "users", "user_id", "plans", "plan_id", ('status', 'starts_at', 'ends_at')),
]


def sync():
    return g.scheduled(Session, GRAPH, VERTICES, EDGES)


def rebuild():
    return g.rebuild(Session, GRAPH, VERTICES, EDGES)


def stats():
    return g.stats(VERTICES, EDGES)


def neighbors(collection, key, depth=1):
    return g.neighbors(GRAPH, f"{collection}/{g.key(key)}", depth)


def export(dest_dir):
    return g.export(dest_dir, VERTICES, EDGES)
