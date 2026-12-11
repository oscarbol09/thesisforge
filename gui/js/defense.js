/**
 * ThesisForge — Defense Simulator Component
 * Conducts turn-based socratic oral thesis defense simulations with real-time feedback and grading.
 * Migrated to WebSocket bidirectional streaming /api/defense/ws/${sessionId} with bearer subprotocol.
 */

function defenseComponent() {
  let projectRevision = 0;
  const isCurrent = (id, revision) => projectRevision === revision && Alpine.store('app').activeProject?.id === id;
  const initialState = () => ({
    activeSession: null,
    studentAnswer: '',
    isStarting: false,
    isSubmittingTurn: false,
    // WebSocket state
    ws: null,
    sessionId: null,
    isDeliberating: false,
  });

  return { ...initialState(),

    async init() {
      this.$watch('$store.app.activeProject?.id', (id, previousId) => {
        if (id === previousId) return;
        projectRevision += 1;
        Object.assign(this, initialState());
        return this.loadActiveSession();
      });
      await this.loadActiveSession();
    },

    async loadActiveSession() {
      const project = Alpine.store('app').activeProject;
      const revision = projectRevision;
      if (!project) return;

      try {
        const sessions = await Alpine.store('app').api(`/api/defense/projects/${project.id}/sessions`, { silent: true });
        if (!isCurrent(project.id, revision)) return;
        if (sessions && sessions.length > 0) {
          // Take the most recent session
          this.activeSession = sessions[0];
          this.sessionId = this.activeSession.id;
          // Connect WebSocket after loading the session
          this.connectWebSocket(this.sessionId);
        }
      } catch (err) {
        if (isCurrent(project.id, revision)) this.activeSession = null;
      }
    },

    /** Connect to the defense WebSocket with bearer subprotocol */
    connectWebSocket(sessionId) {
      // Close existing connection if any
      if (this.ws) {
        this.ws.close();
        this.ws = null;
      }

      const protocol = 'bearer';
      const wsUrl = `/api/defense/ws/${sessionId}`;

      // Check if WebSocket is supported
      if (typeof window === 'undefined' || !window.WebSocket) {
        console.warn('WebSocket not supported in this environment');
        return;
      }

      this.ws = new WebSocket(wsUrl, protocol);

      this.ws.onopen = () => {
        console.log('Defense WebSocket connected', { sessionId, protocol: this.ws.protocol });
        this.isDeliberating = false;
      };

      this.ws.onmessage = (event) => {
        const data = event.data;
        if (typeof data === 'string') {
          try {
            const message = JSON.parse(data);
            this.handleWebSocketMessage(message);
          } catch (e) {
            console.warn('Failed to parse WebSocket message:', data);
          }
        } else {
          // Binary data - ignore for now
          console.info('Received binary WebSocket message');
        }
      };

      this.ws.onclose = () => {
        console.log('Defense WebSocket disconnected');
        this.ws = null;
        // Optionally attempt reconnect or show offline notice
        this.isDeliberating = false;
      };

      this.ws.onerror = (error) => {
        console.error('Defense WebSocket error:', error);
        this.isDeliberating = false;
      };
    },

    /** Handle incoming WebSocket messages and update reactive state */
    handleWebSocketMessage(message) {
      const eventType = message.event;

      switch (eventType) {
        case 'session_state': {
          // Initialize the session from the initial state sent by the server
          const session = message.session;
          if (session) {
            this.activeSession = session;
            this.sessionId = session.id;
            this.isDeliberating = false;
          }
          break;
        }

        case 'turn_evaluated': {
          // Update the current turn with jury evaluation - hide deliberating indicator
          // as the jury has completed evaluation of this turn
          const turned = message.turn;
          const session = message.session;
          if (turned && session) {
            this.isDeliberating = false;
            // Update the active session with the evaluated turn
            this.activeSession = session;
          }
          break;
        }

        case 'defense_completed': {
          // Defense has completed - show final results
          const session = message.session;
          if (session) {
            this.activeSession = session;
            this.isDeliberating = false;
          }
          break;
        }

        case 'error': {
          // Show error message from the server
          const errMsg = message.message || 'Error desconocido en la sesión de defensa';
          console.error('Defense WebSocket error:', errMsg);
          this.isDeliberating = false;
          // Could optionally show a toast here, but the REST path handles toasts
          break;
        }

        case 'ping': {
          // Keepalive response - send pong if needed
          if (this.ws && this.ws.readyState === WebSocket.OPEN) {
            this.ws.send(JSON.stringify({ event: 'pong' }));
          }
          break;
        }

        default: {
          console.log('Received unknown WebSocket event:', eventType, message);
          break;
        }
      }
    },

    /** Send a student reply via WebSocket instead of HTTP POST */
    async submitAnswer() {
      const projectId = Alpine.store('app').activeProject?.id;
      const revision = projectRevision;
      if (!this.activeSession || !this.studentAnswer.trim()) return;

      this.isSubmittingTurn = true;
      this.isDeliberating = true; // Show "deliberating" indicator while jury evaluates

      try {
        // Emit reply event via WebSocket
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
          const payload = {
            turn_index: this.activeSession.current_turn_index,
            student_answer: this.studentAnswer.trim()
          };
          this.ws.send(JSON.stringify({ event: 'reply', ...payload }));
          // Note: The server will broadcast turn_evaluated back to all connected clients
        } else {
          // Fallback to REST API if WebSocket is not available
          console.warn('WebSocket not available, falling back to REST API');
          const updated = await Alpine.store('app').api(`/api/defense/sessions/${this.activeSession.id}/reply`, {
            method: 'POST',
            body: JSON.stringify({
              turn_index: this.activeSession.current_turn_index,
              student_answer: this.studentAnswer.trim()
            })
          });
          if (!isCurrent(projectId, revision)) return;
          this.activeSession = updated;
        }

        this.studentAnswer = '';
        this.isSubmittingTurn = false;
        this.isDeliberating = false; // Hide deliberating indicator after evaluation

        Alpine.store('app').toast('success', 'Réplica Evaluada', 'El jurado evaluó tu respuesta.');
        await Alpine.store('app').refreshActiveProject();
      } catch (err) {
        this.isSubmittingTurn = false;
        this.isDeliberating = false;
        // Error toast handled in api() / WebSocket error handler
      }
    },

    /** Start defense and establish WebSocket connection */
    async startDefense() {
      const project = Alpine.store('app').activeProject;
      const revision = projectRevision;
      if (!project) return;

      this.isStarting = true;
      try {
        const session = await Alpine.store('app').api(`/api/defense/projects/${project.id}/start`, {
          method: 'POST',
          body: JSON.stringify({ force_new: Boolean(this.activeSession) })
        });
        if (!isCurrent(project.id, revision)) return;
        this.activeSession = session;
        this.studentAnswer = '';
        this.sessionId = session.id;
        // Connect WebSocket after starting the session
        this.connectWebSocket(this.sessionId);
        Alpine.store('app').toast('success', 'Defensa Iniciada', 'El tribunal ha formulado la primera pregunta de sustentación.');
      } catch (err) {
        // Error toast handled in api()
      } finally {
        if (isCurrent(project.id, revision)) this.isStarting = false;
      }
    },

    getJurorRoleLabel(role) {
      const roles = {
        metodologo: 'Metodólogo',
        especialista_tematico: 'Especialista Temático',
        auditor_estadistico: 'Auditor Estadístico',
        abogado_del_diablo: 'Abogado del Diablo',
      };
      return roles[role] || role;
    },

    getDefenseStatusLabel(status) {
      const labels = {
        in_progress: 'En Curso',
        passed_with_honors: 'Aprobado con Honores (Magna Cum Laude)',
        passed: 'Aprobado Satisfactoriamente',
        needs_revision: 'Requiere Revisión Posterior',
        failed: 'No Aprobado',
      };
      return labels[status] || status;
    },

    render() {
      const app = Alpine.store('app');
      const project = app.activeProject;
      if (!project) {
        return `
          <div class="card p-12 text-center max-w-md mx-auto space-y-4">
            <h3 class="font-bold text-lg text-[var(--text-primary)]">Ningún Proyecto Seleccionado</h3>
            <p class="text-sm text-[var(--text-secondary)]">Selecciona un proyecto para iniciar la simulación socrática de defensa oral.</p>
            <button class="btn btn-primary" @click="$store.app.activeTab = 'dashboard'">Ir al Panel de Proyectos</button>
          </div>
        `;
      }

      const session = this.activeSession;
      const isCompleted = session && session.status !== 'in_progress';
      const currentTurn = session?.turns?.[session.current_turn_index];

      // Determine if we're currently waiting for jury evaluation
      const isWaitingForEvaluation = this.isDeliberating || (session && !session.turns?.[session.current_turn_index]?.is_answered && this.isSubmittingTurn);

      return `
        <div class="space-y-8 max-w-5xl mx-auto">

          <!-- Header -->
          <div class="flex flex-col md:flex-row md:items-center md:justify-between gap-4">
            <div>
              <div class="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)] mb-1">
                <span>Fase 6</span>
                <span>•</span>
                <span>Sustentación Oral Socrática</span>
              </div>
              <h2 class="text-2xl font-bold tracking-tight text-[var(--text-primary)]">Simulador Interactivo de Defensa de Tesis</h2>
              <p class="text-sm text-[var(--text-secondary)] mt-1">Enfrenta rondas de preguntas desafiantes formuladas por los jurados y recibe retroalimentación inmediata sobre tus réplicas.</p>
            </div>

            ${!session || isCompleted ? `
              <button
                class="btn btn-primary btn-lg shrink-0"
                @click="startDefense()"
                :disabled="isStarting"
              >
                <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M14.752 11.168l-3.197-2.132A1 1 0 0010 9.87v4.263a1 1 0 001.555.832l3.197-2.132a1 1 0 000-1.664z"/><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
                <span x-show="!isStarting">${session ? 'Iniciar Nueva Sustentación' : 'Iniciar Sustentación Oral'}</span>
                <span x-show="isStarting">Iniciando sesión...</span>
              </button>
            ` : ''}
          </div>

          <!-- Empty State (No Session Yet) -->
          ${!session ? `
            <div class="card p-12 text-center max-w-lg mx-auto space-y-4">
              <div class="w-16 h-16 rounded-xl bg-blue-50 text-blue-600 flex items-center justify-center mx-auto">
                <svg class="w-8 h-8" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 8h2a2 2 0 012 2v6a2 2 0 01-2 2h-2v4l-4-4H9a1.994 1.994 0 01-1.414-.586m0 0L11 14h4a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2v4l.586-.586z"/></svg>
              </div>
              <div>
                <h3 class="font-bold text-lg text-[var(--text-primary)]">Preparación para la Sustentación Oral</h3>
                <p class="text-sm text-[var(--text-secondary)] mt-1">Inicia una simulación de 4 turnos para medir tu capacidad argumentativa y dominio del manuscrito.</p>
              </div>
            </div>
          ` : ''}

          <!-- Active Session Canvas -->
          ${session ? `
            <div class="space-y-6">

              <!-- Session Header Telemetry -->
              <div class="card p-5 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
                <div class="flex items-center gap-3">
                  <div class="w-10 h-10 rounded-md bg-blue-600 text-white flex items-center justify-center font-bold text-sm">
                    ${session.current_turn_index + 1}/${session.total_turns}
                  </div>
                  <div>
                    <h4 class="font-bold text-sm text-[var(--text-primary)]">Turno Actual: ${session.current_turn_index + 1} de ${session.total_turns}</h4>
                    <p class="text-xs text-[var(--text-muted)]">Estado: <span class="font-semibold text-blue-600">${app.escapeHtml(this.getDefenseStatusLabel(session.status))}</span></p>
                  </div>
                </div>

                ${session.final_score !== null && session.final_score !== undefined ? `
                  <div class="flex items-baseline gap-2 bg-[var(--bg-subtle)] p-2.5 rounded-lg border border-[var(--border-subtle)]">
                    <span class="text-xs text-[var(--text-muted)] font-semibold">Puntaje Final:</span>
                    <span class="text-xl font-bold tabular-nums text-emerald-600">${session.final_score.toFixed(1)} / 100</span>
                  </div>
                ` : ''}
              </div>

              <!-- Turns Conversation Timeline -->
              <div class="space-y-6">
                ${(session.turns || []).map((t, idx) => `
                  <div class="card p-6 space-y-4 ${idx === session.current_turn_index && !t.is_answered ? 'ring-2 ring-blue-500 border-transparent shadow-md' : ''}">

                    <!-- Juror Question Row -->
                    <div class="flex items-start gap-4">
                      <div class="w-9 h-9 rounded-full bg-blue-100 dark:bg-blue-950/60 text-blue-700 dark:text-blue-400 font-bold text-xs flex items-center justify-center shrink-0 mt-0.5">
                        J${idx + 1}
                      </div>
                      <div class="space-y-1.5 flex-1">
                        <div class="flex items-center gap-2">
                          <span class="font-bold text-sm text-[var(--text-primary)]">${app.escapeHtml(t.juror_name)}</span>
                          <span class="badge badge-note text-[10px]">${app.escapeHtml(this.getJurorRoleLabel(t.juror_role))}</span>
                          <span class="text-xs text-[var(--text-muted)]">• Eje: ${app.escapeHtml(t.focus_area)}</span>
                        </div>
                        <p class="text-sm font-medium text-[var(--text-primary)] leading-relaxed">${app.escapeHtml(t.question)}</p>
                      </div>
                    </div>

                    <!-- Student Answer (if answered) -->
                    ${t.student_answer ? `
                      <div class="flex items-start gap-4 pl-6 sm:pl-10 border-l-2 border-emerald-500/40 mt-3">
                        <div class="w-8 h-8 rounded-full bg-emerald-100 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-400 font-bold text-xs flex items-center justify-center shrink-0 mt-0.5">
                          Tú
                        </div>
                        <div class="space-y-1 flex-1">
                          <span class="font-semibold text-xs text-[var(--text-muted)]">Tu Réplica:</span>
                          <p class="text-xs text-[var(--text-secondary)] leading-relaxed">${app.escapeHtml(t.student_answer)}</p>
                        </div>
                      </div>
                    ` : ''}

                    <!-- Juror Feedback & Score -->
                    ${t.juror_feedback ? `
                      <div class="p-3.5 rounded-lg bg-[var(--bg-subtle)] text-xs border border-[var(--border-subtle)] space-y-1.5 mt-2">
                        <div class="flex items-center justify-between">
                          <span class="font-semibold text-blue-600">Evaluación del Jurado:</span>
                          <span class="font-bold tabular-nums ${t.turn_score >= 80 ? 'text-emerald-600' : 'text-amber-600'}">Calificación: ${t.turn_score?.toFixed(0) || 0} pts</span>
                        </div>
                        <p class="text-[var(--text-secondary)] leading-relaxed">${app.escapeHtml(t.juror_feedback)}</p>
                      </div>
                    ` : ''}

                    <!-- Active Input (if this turn is unanswered) -->
                    ${idx === session.current_turn_index && !t.is_answered ? `
                      <div class="pt-4 border-t border-[var(--border-subtle)] space-y-3">
                        <!-- deliberating indicator when waiting for jury -->
                        ${this.isDeliberating ? `
                          <div class="flex items-center justify-between text-xs text-[var(--text-muted)] mb-2">
                            <span>Jurado deliberando...</span>
                            <span class="animate-spin w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"/><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z"></path></span>
                          </div>
                        ` : ''}
                        <label class="block text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">Redacta tu Réplica Argumentativa:</label>
                        <textarea
                          x-model="studentAnswer"
                          rows="4"
                          placeholder="Sustenta tu postura con respaldo metodológico, datos empíricos o asumiendo honestamente las limitaciones..."
                          class="w-full text-sm"
                          :disabled="isSubmittingTurn"
                        ></textarea>

                        <div class="flex justify-end">
                          <button
                            class="btn btn-primary btn-sm"
                            @click="submitAnswer()"
                            :disabled="isSubmittingTurn || !studentAnswer.trim()"
                          >
                            <span x-show="!isSubmittingTurn">Emitir Réplica al Jurado</span>
                            <span x-show="isSubmittingTurn">Evaluando respuesta...</span>
                          </button>
                        </div>
                      </div>
                    ` : ''}
                  </div>
                `).join('')}
              </div>

              <!-- Completed Summary Banner -->
              ${isCompleted ? `
                <div class="card p-6 bg-emerald-50 dark:bg-emerald-950/40 border-emerald-300 dark:border-emerald-800 text-center space-y-3">
                  <div class="w-12 h-12 rounded-full bg-emerald-100 text-emerald-600 flex items-center justify-center mx-auto">
                    <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 13l4 4L19 7"/></svg>
                  </div>
                  <div>
                    <h3 class="font-bold text-lg text-emerald-900 dark:text-emerald-200">Sustentación Oral Culminada</h3>
                    <p class="text-sm text-emerald-700 dark:text-emerald-300 mt-1">${app.escapeHtml(session.final_remarks || 'Has completado todos los turnos de sustentación con éxito.')}</p>
                  </div>
                </div>
              ` : ''}

            </div>
          ` : ''}
        </div>
      `;
    }
  };
}