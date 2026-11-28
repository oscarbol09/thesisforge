"""Regression coverage for mixed-methods validation."""

from unittest.mock import MagicMock

import pytest

from thesisforge.advisor.consistency_matrix import ConsistencyMatrixEngine
from thesisforge.advisor.service import AdvisorService
from thesisforge.advisor.state_machine import AdvisorStep
from thesisforge.advisor.validators import MethodologyValidator
from thesisforge.jury.evaluator import MultiAgentJuryEngine
from thesisforge.llm.router import LLMRouter
from thesisforge.models import (
    AuditSeverity,
    MeasurementScale,
    MethodologyDTO,
    ProjectStateDTO,
    QualitativeCategoryDTO,
    ResearchApproach,
    VariableOperationalizationDTO,
)
from thesisforge.repository.project_repository import ProjectRepository


@pytest.mark.parametrize("diagnostic", ["indicadores operacionales", "definición conceptual"])
def test_mixed_audit_flags_incomplete_variables_and_categories(diagnostic: str) -> None:
    project = ProjectStateDTO(
        methodology=MethodologyDTO(approach=ResearchApproach.MIXTO),
        operationalized_variables=[VariableOperationalizationDTO(name="Asistencia", indicators=[])],
        qualitative_categories=[QualitativeCategoryDTO(name="Participación", definition="")],
    )

    issues = MethodologyValidator.audit_project(project)["issues"]

    assert any(diagnostic in issue for issue in issues)


@pytest.mark.parametrize(
    ("scale", "compatible"),
    [(MeasurementScale.NOMINAL, False), (MeasurementScale.RAZON, True)],
)
def test_mixed_consistency_matrix_checks_pearson_scale(
    scale: MeasurementScale, compatible: bool
) -> None:
    project = ProjectStateDTO(
        methodology=MethodologyDTO(approach=ResearchApproach.MIXTO, analysis_technique="pearson"),
        operationalized_variables=[
            VariableOperationalizationDTO(name="Asistencia", measurement_scale=scale)
        ],
    )

    report = ConsistencyMatrixEngine.build_matrix(project)

    assert report.rows[0].is_scale_compatible is compatible


@pytest.mark.asyncio
async def test_mixed_advisor_returns_hypothesis_step_when_missing() -> None:
    project = ProjectStateDTO(
        title="Asistencia y participación en el aula",
        topic="Participación en el aula",
        area_of_study="Educación",
        research_problem="La asistencia y la participación son variables del estudio.",
        research_question="¿Cómo se relacionan la asistencia y la participación?",
        general_objective="Analizar la relación entre asistencia y participación.",
        specific_objectives=["Medir la asistencia en el aula."],
        methodology=MethodologyDTO(approach=ResearchApproach.MIXTO, design="Correlacional"),
    )
    repo = MagicMock(spec=ProjectRepository)
    repo.get_project.return_value = project
    advisor = AdvisorService(repo, MagicMock(spec=LLMRouter))

    status = await advisor.get_interview_status(project.id)

    assert status["current_step"] == AdvisorStep.HYPOTHESIS.value


@pytest.mark.parametrize(
    ("design", "hypothesis", "expects_issue"),
    [
        ("Correlacional", None, True),
        ("Descriptivo", None, False),
        ("Correlacional", "La asistencia se asocia con la participación.", False),
    ],
)
def test_mixed_jury_checks_missing_hypothesis_for_relevant_designs(
    design: str, hypothesis: str | None, expects_issue: bool
) -> None:
    project = ProjectStateDTO(
        hypothesis=hypothesis,
        methodology=MethodologyDTO(approach=ResearchApproach.MIXTO, design=design),
    )

    issues = MultiAgentJuryEngine()._run_rule_based_audit(project)

    has_issue = any(
        issue.chapter_or_section == "Capítulo 1: Hipótesis"
        and issue.severity == AuditSeverity.MAJOR
        for issue in issues
    )
    assert has_issue is expects_issue
