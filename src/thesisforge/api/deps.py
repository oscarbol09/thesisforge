"""Dependency injection providers for FastAPI endpoints."""

from collections.abc import AsyncGenerator
from functools import lru_cache

from fastapi import Depends
from starlette.requests import HTTPConnection

from thesisforge.advisor.service import AdvisorService
from thesisforge.config import AppSettings, get_settings
from thesisforge.core.auth import get_current_owner
from thesisforge.core.security import LocalKeyVault
from thesisforge.drafting.service import DraftService
from thesisforge.export.bundle import ProjectBundleService
from thesisforge.export.service import ExportService
from thesisforge.jury.service import JuryService
from thesisforge.llm.router import LLMRouter
from thesisforge.rag.resources import RAGServiceResources
from thesisforge.rag.service import RAGService
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.jury_repository import JuryRepository
from thesisforge.repository.keystore_repository import SecureKeyStoreRepository
from thesisforge.repository.preferences_repository import LLMPreferencesRepository
from thesisforge.repository.project_repository import ProjectRepository


@lru_cache(maxsize=1)
def get_db_manager() -> DatabaseManager:
    """Singleton database manager dependency."""
    settings = get_settings()
    return DatabaseManager(settings.database_url)


@lru_cache(maxsize=1)
def get_key_vault() -> LocalKeyVault:
    """Singleton key vault dependency."""
    settings = get_settings()
    return LocalKeyVault(settings.master_key)


def get_project_repository(
    db: DatabaseManager = Depends(get_db_manager),
    owner_id: str = Depends(get_current_owner),
) -> ProjectRepository:
    """Project repository dependency."""
    return ProjectRepository(db, owner_id)


def get_keystore_repository(
    db: DatabaseManager = Depends(get_db_manager),
    vault: LocalKeyVault = Depends(get_key_vault),
) -> SecureKeyStoreRepository:
    """Secure key store repository dependency."""
    return SecureKeyStoreRepository(db, vault)


def get_preferences_repository(
    db: DatabaseManager = Depends(get_db_manager),
    owner_id: str = Depends(get_current_owner),
) -> LLMPreferencesRepository:
    """Owner-scoped LLM preference repository dependency."""
    return LLMPreferencesRepository(db, owner_id)


def get_llm_router(
    settings: AppSettings = Depends(get_settings),
    keystore: SecureKeyStoreRepository = Depends(get_keystore_repository),
    preferences: LLMPreferencesRepository = Depends(get_preferences_repository),
) -> LLMRouter:
    """LLM Router dependency wired to the owner's saved provider and model."""
    return LLMRouter(
        settings=settings,
        keystore_repo=keystore,
        preferences_repo=preferences,
    )


def get_advisor_service(
    project_repo: ProjectRepository = Depends(get_project_repository),
    llm_router: LLMRouter = Depends(get_llm_router),
) -> AdvisorService:
    """Advisor service dependency."""
    return AdvisorService(project_repo=project_repo, llm_router=llm_router)


async def get_rag_service(
    connection: HTTPConnection,
    db: DatabaseManager = Depends(get_db_manager),
    project_repo: ProjectRepository = Depends(get_project_repository),
    llm_router: LLMRouter = Depends(get_llm_router),
    settings: AppSettings = Depends(get_settings),
    keystore: SecureKeyStoreRepository = Depends(get_keystore_repository),
) -> AsyncGenerator[RAGService, None]:
    """Provide a request-scoped service over app-scoped RAG resources."""
    persist_directory = settings.rag.chroma_dir
    is_memory = settings.environment == "test"
    embedding_provider = settings.rag.embedding_provider
    semantic_scholar_api_key = (
        (await keystore.get_key("semantic_scholar")) or settings.semantic_scholar_api_key or None
    )

    resources: RAGServiceResources | None = getattr(connection.app.state, "rag_resources", None)
    if resources is not None and not resources.matches(
        db, persist_directory, is_memory, embedding_provider, settings.crossref_mailto
    ):
        resources = None

    owns_resources = resources is None
    if resources is None:
        resources = RAGServiceResources(
            db_manager=db,
            persist_directory=persist_directory,
            is_memory=is_memory,
            embedding_provider=embedding_provider,
            crossref_mailto=settings.crossref_mailto,
        )

    try:
        service = RAGService(
            db_manager=db,
            project_repo=project_repo,
            llm_router=llm_router,
            persist_dir=persist_directory,
            is_memory=is_memory,
            candidate_threshold=settings.rag.evidence_candidate_threshold,
            support_threshold=settings.rag.evidence_support_threshold,
            embedding_provider=embedding_provider,
            resources=resources,
            semantic_scholar_api_key=semantic_scholar_api_key,
        )
        try:
            yield service
        finally:
            await service.close()
    finally:
        if owns_resources:
            await resources.close()


def get_draft_service(
    db: DatabaseManager = Depends(get_db_manager),
    project_repo: ProjectRepository = Depends(get_project_repository),
    llm_router: LLMRouter = Depends(get_llm_router),
    rag_service: RAGService = Depends(get_rag_service),
) -> DraftService:
    """Drafting service dependency for section generation and memory."""
    return DraftService(
        db_manager=db,
        project_repo=project_repo,
        llm_router=llm_router,
        rag_service=rag_service,
    )


def get_export_service(
    db: DatabaseManager = Depends(get_db_manager),
    project_repo: ProjectRepository = Depends(get_project_repository),
) -> ExportService:
    """Export service dependency for APA 7 document compilation."""
    return ExportService(db_manager=db, project_repo=project_repo)


def get_jury_repository(
    db: DatabaseManager = Depends(get_db_manager),
    owner_id: str = Depends(get_current_owner),
) -> JuryRepository:
    """Jury repository dependency."""
    return JuryRepository(db, owner_id)


def get_jury_service(
    db: DatabaseManager = Depends(get_db_manager),
    project_repo: ProjectRepository = Depends(get_project_repository),
    jury_repo: JuryRepository = Depends(get_jury_repository),
    llm_router: LLMRouter = Depends(get_llm_router),
) -> JuryService:
    """Jury service dependency for project audits and oral defense simulations."""
    return JuryService(
        db_manager=db,
        project_repo=project_repo,
        jury_repo=jury_repo,
        llm_router=llm_router,
    )


def get_project_bundle_service(
    project_repo: ProjectRepository = Depends(get_project_repository),
) -> ProjectBundleService:
    """Project bundle service dependency for .thesisforge archive exports."""
    return ProjectBundleService(project_repo=project_repo)


async def get_project_bundle_import_service(
    project_repo: ProjectRepository = Depends(get_project_repository),
    rag_service: RAGService = Depends(get_rag_service),
) -> ProjectBundleService:
    """Bundle service wired with the RAG rebuilder used after archive restores."""
    return ProjectBundleService(project_repo=project_repo, vector_index=rag_service)
