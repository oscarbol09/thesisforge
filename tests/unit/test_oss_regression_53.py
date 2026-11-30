"""Regression tests for input handling in the methodological interview."""

from unittest.mock import Mock

import pytest

from thesisforge.advisor.service import AdvisorService
from thesisforge.advisor.state_machine import AdvisorStep
from thesisforge.llm.router import LLMRouter
from thesisforge.models import ProjectStateDTO
from thesisforge.repository.project_repository import ProjectRepository


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "field", "text"),
    [
        (AdvisorStep.SETUP, "title", "Hábitos de lectura en Lima"),
        (AdvisorStep.TOPIC_AND_AREA, "topic", "Comprensión lectora"),
        (
            AdvisorStep.PROBLEM_STATEMENT,
            "research_problem",
            "La comprensión lectora ha disminuido.",
        ),
        (AdvisorStep.RESEARCH_QUESTION, "research_question", "¿Cómo varía la comprensión lectora?"),
        (AdvisorStep.OBJECTIVES, "general_objective", "Analizar la comprensión lectora."),
        (AdvisorStep.HYPOTHESIS, "hypothesis", "La práctica mejora la comprensión lectora."),
    ],
)
async def test_process_step_saves_unwrapped_input(step: AdvisorStep, field: str, text: str) -> None:
    project = ProjectStateDTO()
    repo = Mock(spec=ProjectRepository)
    repo.get_project.return_value = project
    llm = Mock(spec=LLMRouter)
    llm.complete_json.side_effect = RuntimeError("LLM unavailable")
    service = AdvisorService(repo, llm)

    result = await service.process_step(project.id, step, f"  {text}  ")

    repo.update_project.assert_awaited_once()
    saved_project = repo.update_project.await_args.args[0]
    assert getattr(saved_project, field) == text
    if step == AdvisorStep.RESEARCH_QUESTION:
        assert result["ai_analysis"]["is_valid"] is True
    if step in (AdvisorStep.PROBLEM_STATEMENT, AdvisorStep.OBJECTIVES):
        prompt = llm.complete_json.await_args.args[0]
        assert f"<user_input>{text}</user_input>" in prompt
