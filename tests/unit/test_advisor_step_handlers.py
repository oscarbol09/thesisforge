"""Unit tests for the advisor steps that complete the methodological interview."""

from unittest.mock import AsyncMock, Mock

import pytest

from thesisforge.advisor.service import AdvisorService
from thesisforge.advisor.state_machine import ADVISOR_STEP_ORDER, AdvisorStep
from thesisforge.llm.router import LLMRouter
from thesisforge.models import (
    EpistemologicalParadigm,
    MethodologyDTO,
    ProjectStateDTO,
    ResearchApproach,
    SamplingTechnique,
)
from thesisforge.repository.project_repository import ProjectRepository

EXPECTED_SKIPPED: dict[ResearchApproach, frozenset[AdvisorStep]] = {
    ResearchApproach.CUANTITATIVO: frozenset({AdvisorStep.CATEGORIES}),
    ResearchApproach.CUALITATIVO: frozenset(
        {AdvisorStep.HYPOTHESIS, AdvisorStep.OPERATIONALIZATION}
    ),
    ResearchApproach.MIXTO: frozenset(),
}

PARADIGM_FOR_APPROACH: dict[ResearchApproach, EpistemologicalParadigm] = {
    ResearchApproach.CUANTITATIVO: EpistemologicalParadigm.POSITIVISTA,
    ResearchApproach.CUALITATIVO: EpistemologicalParadigm.INTERPRETATIVO,
    ResearchApproach.MIXTO: EpistemologicalParadigm.PRAGMATICO,
}


def _service(project: ProjectStateDTO) -> AdvisorService:
    repo = Mock(spec=ProjectRepository)
    repo.get_project.return_value = project
    repo.update_project = AsyncMock()
    llm = Mock(spec=LLMRouter)
    llm.complete_json = AsyncMock(return_value={})
    return AdvisorService(repo, llm)


def _form_for_step(step: AdvisorStep, approach: ResearchApproach) -> dict[str, object]:
    if step == AdvisorStep.TOPIC_AND_AREA:
        return {"area_of_study": "Educación", "topic": "Evaluación del aprendizaje"}
    if step == AdvisorStep.PARADIGM_AND_APPROACH:
        return {
            "methodology": {
                "approach": approach.value,
                "paradigm": PARADIGM_FOR_APPROACH[approach].value,
            }
        }
    if step == AdvisorStep.PROBLEM_STATEMENT:
        return {
            "research_problem": (
                "En las universidades se evidencia una brecha entre la evaluación sumativa "
                "y el desarrollo de competencias, con consecuencias en el aprendizaje."
            )
        }
    if step == AdvisorStep.RESEARCH_QUESTION:
        return {
            "research_question": "¿En qué medida la evaluación formativa mejora el aprendizaje?"
        }
    if step == AdvisorStep.OBJECTIVES:
        return {
            "general_objective": "Analizar el efecto de la evaluación formativa en el aprendizaje.",
            "specific_objectives": [
                "Diagnosticar las prácticas de evaluación actuales.",
                "Evaluar la relación entre retroalimentación y rendimiento.",
            ],
            "variables": ["Evaluación formativa", "Rendimiento"],
        }
    if step == AdvisorStep.HYPOTHESIS:
        return {"hypothesis": "La evaluación formativa se asocia con un mayor rendimiento."}
    if step == AdvisorStep.OPERATIONALIZATION:
        return {
            "operationalized_variables": [
                {
                    "name": "Evaluación formativa",
                    "dimensions": ["Retroalimentación"],
                    "indicators": ["Frecuencia de comentarios"],
                }
            ]
        }
    if step == AdvisorStep.CATEGORIES:
        return {
            "qualitative_categories": [
                {
                    "name": "Experiencia de evaluación",
                    "definition": "Sentido atribuido por los estudiantes a la evaluación.",
                    "subcategories": ["Retroalimentación percibida"],
                }
            ]
        }
    if step == AdvisorStep.METHODOLOGY_DESIGN:
        return {
            "methodology": {
                "design": "Diseño transversal correlacional",
                "analysis_technique": "Correlación de Pearson",
                "population": "Estudiantes de pregrado",
                "sample": "100 participantes",
                "instruments": ["Cuestionario de evaluación"],
            }
        }
    if step == AdvisorStep.ETHICS_AND_SAMPLING:
        return {
            "methodology": {
                "sampling_technique": SamplingTechnique.PROBABILISTICO_ALEATORIO.value,
                "ethical_considerations": ["Consentimiento informado", "Confidencialidad"],
                "inclusion_criteria": ["Estudiante matriculado"],
                "exclusion_criteria": ["Menor de 18 años"],
                "ethical_approval_status": "approved",
            }
        }
    return {}


@pytest.mark.asyncio
@pytest.mark.parametrize("approach", list(ResearchApproach))
async def test_full_advisor_cycle_for_each_approach(approach: ResearchApproach) -> None:
    """Every AdvisorStep is processed and the new steps route by approach."""
    project = ProjectStateDTO(title="Evaluación y aprendizaje", area_of_study="Educación")
    service = _service(project)
    expected_skipped = {step.value for step in EXPECTED_SKIPPED[approach]}
    expected_next = {
        AdvisorStep.PARADIGM_AND_APPROACH: AdvisorStep.PROBLEM_STATEMENT,
        AdvisorStep.OPERATIONALIZATION: (
            AdvisorStep.METHODOLOGY_DESIGN
            if approach == ResearchApproach.CUANTITATIVO
            else AdvisorStep.CATEGORIES
        ),
        AdvisorStep.CATEGORIES: AdvisorStep.METHODOLOGY_DESIGN,
        AdvisorStep.ETHICS_AND_SAMPLING: AdvisorStep.CONSISTENCY_AUDIT,
    }

    for step in ADVISOR_STEP_ORDER:
        result = await service.process_step(
            project.id,
            step,
            "",
            form_data=_form_for_step(step, approach),
        )

        assert result["step_processed"] == step.value
        if step in (AdvisorStep.SETUP, AdvisorStep.TOPIC_AND_AREA):
            assert result["skipped_steps"] == []
        else:
            assert set(result["skipped_steps"]) == expected_skipped
        ai_analysis = result["ai_analysis"]
        if step in expected_next:
            assert result["next_step"] == expected_next[step].value
            assert ai_analysis["guidelines"]
            assert ai_analysis["socratic_questions"]
            assert ai_analysis["is_valid"] is True
        if step == AdvisorStep.OPERATIONALIZATION:
            assert ai_analysis.get("skipped", False) is (approach == ResearchApproach.CUALITATIVO)
        if step == AdvisorStep.CATEGORIES:
            assert ai_analysis.get("skipped", False) is (approach == ResearchApproach.CUANTITATIVO)

    assert project.methodology.approach is approach
    assert project.methodology.sampling_technique is SamplingTechnique.PROBABILISTICO_ALEATORIO
    assert project.ethical_approval_status == "approved"
    assert project.methodology.inclusion_criteria == ["Estudiante matriculado"]


@pytest.mark.asyncio
async def test_mixed_step_guidance_combines_both_views() -> None:
    """Mixed methods exposes the quantitative and qualitative Socratic questions."""
    project = ProjectStateDTO(methodology=MethodologyDTO(approach=ResearchApproach.MIXTO))
    service = _service(project)

    result = await service.process_step(
        project.id, AdvisorStep.ETHICS_AND_SAMPLING, "", form_data={}
    )

    questions = result["ai_analysis"]["socratic_questions"]
    assert any("G*Power" in question for question in questions)
    assert any("participantes por criterio" in question for question in questions)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "form", "diagnostic"),
    [
        (
            AdvisorStep.PARADIGM_AND_APPROACH,
            {
                "methodology": {
                    "approach": ResearchApproach.CUALITATIVO.value,
                    "paradigm": EpistemologicalParadigm.POSITIVISTA.value,
                }
            },
            "Inconsistencia epistemológica",
        ),
        (
            AdvisorStep.OPERATIONALIZATION,
            {
                "methodology": {"approach": ResearchApproach.CUANTITATIVO.value},
                "operationalized_variables": [{"name": "Variable sin indicadores"}],
            },
            "carece de indicadores operacionales",
        ),
        (
            AdvisorStep.CATEGORIES,
            {
                "methodology": {"approach": ResearchApproach.CUALITATIVO.value},
                "qualitative_categories": [{"name": "Categoría sin definición"}],
            },
            "no cuenta con definición conceptual",
        ),
        (
            AdvisorStep.ETHICS_AND_SAMPLING,
            {"methodology": {"approach": ResearchApproach.MIXTO.value}},
            "Seleccione una técnica de muestreo",
        ),
    ],
)
async def test_step_handlers_surface_methodological_issues(
    step: AdvisorStep, form: dict[str, object], diagnostic: str
) -> None:
    """Invalid input is reported instead of silently advancing the interview."""
    project = ProjectStateDTO()
    service = _service(project)

    result = await service.process_step(project.id, step, "", form_data=form)

    assert result["ai_analysis"]["is_valid"] is False
    assert any(diagnostic in issue for issue in result["ai_analysis"]["issues"])
