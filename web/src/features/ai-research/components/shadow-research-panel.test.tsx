import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';

import { PreferencesProvider } from '../../../app/providers/preferences-provider';
import { ShadowResearchPanel } from './shadow-research-panel';
import { candidateSourceReport } from '../../../../test-fixtures/shadow-observations';

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    headers: { 'Content-Type': 'application/json' },
    status,
  });
}

test.each([
  { responseId: 8, responseStatus: 200, available: true, withBaseline: false },
  { responseId: 9, responseStatus: 200, available: false, withBaseline: false },
  { responseId: 8, responseStatus: 503, available: false, withBaseline: false },
  { responseId: 8, responseStatus: 200, available: true, withBaseline: true },
])(
  'reads exact source metrics without inventing missing comparison values ($responseId/$responseStatus)',
  async ({ responseId, responseStatus, available, withBaseline }) => {
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    const candidate = status.candidates[0];
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, _init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/api/ai/strategy-research/shadow-automation'))
          return jsonResponse({
            ...status,
            candidates: [
              {
                ...candidate,
                candidate_result_id: 8,
                comparison: {
                  ...candidate.comparison,
                  baseline: withBaseline
                    ? candidate.comparison.baseline
                    : undefined,
                  candidate: undefined,
                  research_gate: { status: 'pass', blockers: [] },
                  deployment_validation: {
                    status: 'blocked',
                    checkpoint: null,
                    initial_cash: null,
                    fee_cost_model_reference: null,
                    blockers: ['independent_final_missing'],
                  },
                },
              },
            ],
          });
        if (url === '/api/backtest/results/8')
          return jsonResponse(
            candidateSourceReport(responseId),
            responseStatus,
          );
        if (url.endsWith('/api/strategy-promotion/states'))
          return jsonResponse([]);
        throw new Error('Unexpected request: ' + url);
      },
    );
    vi.stubGlobal('fetch', fetchMock);
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    render(
      <PreferencesProvider>
        <QueryClientProvider client={queryClient}>
          <ShadowResearchPanel />
        </QueryClientProvider>
      </PreferencesProvider>,
    );
    if (available) {
      const metrics = await screen.findByLabelText('Source report metrics');
      expect(within(metrics).getAllByText(/^[-−]?0(?:\.0+)?%$/)).toHaveLength(
        2,
      );
      expect(within(metrics).getByText('0.00')).toBeTruthy();
    } else {
      expect(
        await screen.findByText(
          'Comparison metrics are absent from the candidate registry. Inspect the source report in Strategy Backtest.',
        ),
      ).toBeTruthy();
      expect(screen.queryByLabelText('Source report metrics')).toBeNull();
    }
    expect(
      within(screen.getByTestId('research-evidence-next-step')).getByText(
        'Independent final validation is missing',
      ),
    ).toBeTruthy();
    expect(
      fetchMock.mock.calls.some(
        ([input]) => String(input) === '/api/backtest/results/8',
      ),
    ).toBe(true);
    expect(
      fetchMock.mock.calls.every(
        ([, init]) => !init?.method || init.method === 'GET',
      ),
    ).toBe(true);
  },
);

test.each([
  {
    version: 'v2',
    excess: 0.0123,
    evidence: 'complete',
    bound: true,
    expected: 'Worst modeled excess vs baseline at 10/25 bps: 1.23%',
  },
  {
    version: 'v2',
    excess: -0.0234,
    evidence: 'complete',
    bound: true,
    expected: 'Worst modeled excess vs baseline at 10/25 bps: -2.34%',
  },
  {
    version: 'v2',
    excess: null,
    evidence: 'unavailable',
    bound: true,
    expected: 'Cost stress evidence missing or incomparable',
  },
  {
    version: 'v1',
    excess: 0.0123,
    evidence: 'complete',
    bound: true,
    expected: 'Legacy ranking · cost stress comparison not recorded',
  },
  {
    version: 'v2',
    excess: 0.0123,
    evidence: 'complete',
    bound: false,
    expected: 'Cost stress evidence missing or incomparable',
  },
])(
  'shows saved research-winner cost stress honestly: $version $evidence $excess bound=$bound',
  async ({ version, excess, evidence, bound, expected }) => {
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    const response = {
      ...status,
      daily_research_winner_candidate_id: 'candidate-1',
      daily_selections: status.daily_selections.map((selection) => ({
        ...selection,
        research_recommendation: {
          schema_version: `karkinos.ai.normalized_daily_research_recommendation.${version}`,
          status: 'best_available_for_further_research',
          research_winner_candidate_id: bound
            ? 'candidate-1'
            : 'candidate-other',
          account_qualified: false,
          ranked_candidates: [
            {
              candidate_id: 'candidate-1',
              rank: 1,
              cost_stress: {
                status: evidence,
                reason:
                  evidence === 'unavailable'
                    ? 'cost_stress_evidence_missing'
                    : null,
                worst_excess_return: excess,
              },
            },
          ],
        },
      })),
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/ai/strategy-research/shadow-automation'))
          return jsonResponse(response);
        if (url.endsWith('/api/strategy-promotion/states'))
          return jsonResponse([]);
        throw new Error('Unexpected request: ' + url);
      }),
    );
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    render(
      <PreferencesProvider>
        <QueryClientProvider client={queryClient}>
          <ShadowResearchPanel />
        </QueryClientProvider>
      </PreferencesProvider>,
    );
    expect(await screen.findByText(expected, { exact: false })).toBeTruthy();
    const candidates = screen.getByTestId(
      'shadow-research-candidate-workspace',
    );
    for (const supporting of [
      screen.getByTestId('strategy-champion-spotlight'),
      screen.getByTestId('shadow-research-qualification'),
      screen.getByTestId('automatic-publication-policy'),
    ]) {
      expect(
        candidates.compareDocumentPosition(supporting) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
    expect(
      screen.getByText(
        'Best available for research · account qualification not evaluated',
        { exact: false },
      ),
    ).toBeTruthy();
  },
);

const status = {
  schema_version: 'karkinos.ai.shadow_research_automation.v1',
  policy: {
    schema_version: 'karkinos.ai.shadow_research_policy.v4',
    policy_id: 'ai_shadow_research',
    enabled: true,
    after_close_time: '15:30',
    timezone: 'Asia/Shanghai',
    max_provider_calls_per_market_date: 10,
    daily_token_budget: null,
    token_budget_mode: 'unbounded_daily',
    max_candidates_per_run: 5,
    baseline_backtest_result_id: null,
    research_capital_mode: 'normalized_notional',
    require_complete_account_evidence: false,
    promotion_requires_complete_account_evidence: true,
    research_question:
      'Improve the persisted baseline without increasing risk.',
    updated_by: 'human:owner',
    authorization_recorded: true,
    automatic_strategy_replacement_enabled: false,
    broker_submission_enabled: false,
    production_strategy_mutation_enabled: false,
    human_paper_shadow_approval_required: true,
  },
  kill_switch: { enabled: false, reason: '' },
  usage: {
    market_date: '2026-08-11',
    provider_calls: 2,
    reserved_tokens: 450560,
    actual_tokens: 1900,
  },
  today_provider_activity: {
    schema_version: 'karkinos.ai.provider_local_day_activity.v1',
    local_date: '2026-08-12',
    timezone: 'Asia/Shanghai',
    provider_calls: 1,
    recorded_call_attempts: 1,
    provider_free_rejections: 0,
    last_attempt_at: '2026-08-12T10:06:00+08:00',
    last_attempt_updated_at: '2026-08-12T10:06:10+08:00',
    last_attempt_status: 'completed',
    last_attempt_failure_code: null,
    last_attempt_kind: 'critique',
    last_attempt_market_date: '2026-08-11',
    last_provider_call_at: '2026-08-12T10:06:00+08:00',
    last_provider_call_market_date: '2026-08-11',
    read_only: true,
    provider_contact_performed: false,
    database_writes_performed: false,
    authority_effect: 'none',
  },
  runs: [
    {
      run_id: 'run-1',
      market_date: '2026-08-11',
      status: 'completed',
      candidate_count: 1,
      failure_code: null,
    },
  ],
  candidates: [
    {
      candidate_id: 'candidate-1',
      run_id: 'run-1',
      session_id: 'session-1',
      draft_id: 'draft-1',
      backtest_run_id: 'backtest-1',
      critique_id: 'critique-1',
      baseline_result_id: 7,
      candidate_result_id: 8,
      status: 'awaiting_human_approval',
      recommendation: 'paper_shadow_review',
      promotion_status: 'awaiting_human_approval',
      created_at: '2026-08-11T08:00:00Z',
      updated_at: '2026-08-11T08:00:00Z',
      comparison: {
        economic_hypothesis: 'A slower trend filter reduces churn.',
        risk_impact: 'Delayed exits remain the primary risk.',
        failure_conditions: ['OOS drawdown exceeds baseline'],
        baseline: {
          result_id: 7,
          total_return: 0.05,
          sharpe: 0.6,
          max_drawdown: 0.12,
          total_cost: 30,
          total_commission: 20,
          total_slippage: 10,
          total_trades: 6,
          gross_turnover: 50000,
          oos_fold_count: 2,
          mean_oos_return: 0.02,
          worst_oos_return: -0.01,
          oos_validation_status: 'benchmark_not_supplied',
          evidence_gate_status: 'pass',
          dataset_snapshot_id: 'sha256:latest',
        },
        candidate: {
          result_id: 8,
          total_return: 0.12,
          sharpe: 1.2,
          max_drawdown: 0.08,
          total_cost: 20,
          total_commission: 15,
          total_slippage: 5,
          total_trades: 4,
          gross_turnover: 30000,
          oos_fold_count: 3,
          mean_oos_return: 0.04,
          worst_oos_return: 0.01,
          oos_validation_status: 'benchmark_not_supplied',
          evidence_gate_status: 'pass',
          dataset_snapshot_id: 'sha256:latest',
        },
        deepseek_critique: {
          supported_claims: ['Drawdown improved.'],
          evidence_gaps: ['More regimes are needed.'],
        },
        iteration_lineage: {
          iteration_number: 1,
          total_iterations: 5,
          formula_fingerprint: `sha256:${'1'.repeat(64)}`,
          parent_candidate_id: null,
          parent_draft_id: null,
          parent_formula_fingerprint: null,
          iteration_context_fingerprint: `sha256:${'2'.repeat(64)}`,
          sequential_feedback_bound: true,
        },
        recommendation: 'paper_shadow_review',
        promotion_gate: { status: 'pass', blockers: [] },
      },
      automatic_strategy_replacement_enabled: false,
      production_strategy_mutation_enabled: false,
      broker_submission_enabled: false,
      human_paper_shadow_approval_required: true,
    },
  ],
  daily_selections: [
    {
      schema_version: 'karkinos.ai.daily_strategy_selection.v1',
      selection_id: 'selection-1',
      run_id: 'run-1',
      market_date: '2026-08-11',
      status: 'winner_selected',
      winner_candidate_id: 'candidate-1',
      expected_candidate_count: 5,
      observed_candidate_count: 5,
      eligible_candidate_count: 1,
      blockers: [],
      selection_scope: 'new_candidate_research_only',
      incumbent_strategy_policy:
        'leave_current_human_approved_strategy_unchanged',
      incumbent_strategy_state_changed: false,
      daily_trading_decision_status: 'not_evaluated',
      implies_daily_trading_no_action: false,
      integrity_status: 'verified',
    },
  ],
  daily_backups: [
    {
      schema_version: 'karkinos.ai.daily_strategy_backup_receipt.v1',
      backup_id: 'backup-1',
      run_id: 'run-1',
      market_date: '2026-08-11',
      relative_path: '2026-08-11/backup.json',
      artifact_fingerprint: `sha256:${'a'.repeat(64)}`,
      byte_count: 1024,
      verification_status: 'verified',
      contains_private_account_identifiers: false,
      contains_broker_export_rows: false,
    },
  ],
  daily_new_candidate_winner_id: 'candidate-1',
  daily_winner_candidate_id: 'candidate-1',
  research_outcome: {
    status: 'new_candidate_available_for_human_review',
    new_candidate_winner_id: 'candidate-1',
    incumbent_strategy_policy:
      'leave_current_human_approved_strategy_unchanged',
    incumbent_strategy_state_changed: false,
    daily_trading_decision_status: 'not_evaluated',
    implies_daily_trading_no_action: false,
  },
  provider_call_window: {
    schema_version: 'karkinos.ai.provider_call_window.v1',
    policy_id: 'deepseek.beijing_weekday_peak.v1',
    policy_fingerprint: `sha256:${'f'.repeat(64)}`,
    provider_id: 'deepseek',
    timezone: 'Asia/Shanghai',
    status: 'eligible_off_peak',
    pricing_period: 'off_peak',
    failure_code: null,
    evaluated_at: '2026-08-11T18:00:00+08:00',
    next_eligible_at: null,
    minimum_runway_seconds: 7500,
    provider_call_performed: false,
    authority_effect: 'none',
  },
  automatic_strategy_replacement_enabled: false,
  production_strategy_mutation_enabled: false,
  broker_submission_enabled: false,
  human_paper_shadow_approval_required: true,
  authority_effect: 'research_only',
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test.each([
  {
    gateStatus: 'pass',
    checks: [
      { name: 'source_binding', status: 'pass' },
      { name: 'costs', status: 'pass' },
    ],
    researchGate: undefined,
    expected: 'Historical gate record: 2/2 · pass',
  },
  {
    gateStatus: 'blocked',
    checks: [
      { name: 'source_binding', status: 'pass' },
      { name: 'costs', status: 'fail' },
      { name: 'independent_final', status: 'blocked' },
    ],
    researchGate: undefined,
    expected: 'Historical gate record: 1/3 · blocked',
  },
  {
    gateStatus: 'pass',
    checks: undefined,
    researchGate: undefined,
    expected: 'Historical gate record: pass · check details unavailable',
  },
  {
    gateStatus: 'pass',
    checks: [{ name: 'source_binding', status: 'pass' }],
    researchGate: {
      status: 'blocked',
      blockers: ['research_evidence_missing'],
    },
    expected: 'Historical gate record: blocked · check details unavailable',
  },
])(
  'shows the saved comparison gate without claiming current qualification: $expected',
  async ({ gateStatus, checks, researchGate, expected }) => {
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    window.localStorage.setItem('karkinos.locale', 'en');
    const candidate = status.candidates[0];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/ai/strategy-research/shadow-automation'))
          return jsonResponse({
            ...status,
            candidates: [
              {
                ...candidate,
                comparison: {
                  ...candidate.comparison,
                  research_gate: researchGate,
                  promotion_gate: {
                    status: gateStatus,
                    blockers: gateStatus === 'pass' ? [] : ['evidence_missing'],
                    checks,
                  },
                },
              },
            ],
          });
        if (url.endsWith('/api/strategy-promotion/states'))
          return jsonResponse([]);
        throw new Error('Unexpected request: ' + url);
      }),
    );
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    render(
      <PreferencesProvider>
        <QueryClientProvider client={queryClient}>
          <ShadowResearchPanel />
        </QueryClientProvider>
      </PreferencesProvider>,
    );
    const gate = await screen.findByTestId('research-recorded-gate');
    expect(gate.textContent).toBe(expected);
    expect(gate.className).not.toContain('success');
    expect(
      screen.getByText(
        'Historical gate records do not establish current qualification.',
      ),
    ).toBeTruthy();
    expect(screen.getByText('Historical backtest comparison')).toBeTruthy();
    expect(screen.queryByText(/13\/13 Passed/)).toBeNull();
    expect(screen.queryByText(/Active Gen 7|Queued:.*Gen 8/)).toBeNull();
  },
);

test('authorizes independent validation while account publication remains blocked', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  window.localStorage.setItem('karkinos.locale', 'en');
  const response = {
    ...status,
    simulation_validation_defaults: {
      enabled: false,
      initial_cash: '1000000',
      expires_at: '2027-08-12T16:00:00+08:00',
      statistical_policy: {
        decision_checkpoint: '2026-12-12',
        minimum_observations: 60,
      },
    },
  };
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/shadow-automation/policy') && init?.method === 'PUT') {
        return jsonResponse(status.policy);
      }
      if (url.endsWith('/shadow-automation')) return jsonResponse(response);
      if (url.endsWith('/api/strategy-promotion/states'))
        return jsonResponse([]);
      if (url.endsWith('/automatic-publication-policy')) {
        return jsonResponse({
          policy: { enabled: false, generation: null },
          status: 'disabled',
          blockers: [],
          preview_blockers: [
            'publication_preview_reviewed_fee_checkpoint_not_covered',
          ],
          proposed_binding: null,
          latest_decision: null,
          usable_current_sources: [],
        });
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );
  fireEvent.click(
    await screen.findByLabelText(
      'Start independent forward validation automatically',
    ),
  );
  expect(
    (screen.getByLabelText('Simulated capital (CNY)') as HTMLInputElement)
      .value,
  ).toBe('1000000');
  fireEvent.change(screen.getByLabelText('Simulated capital (CNY)'), {
    target: { value: '500000' },
  });
  fireEvent.click(
    screen.getByText(
      'I have reviewed the scope above and authorize this research policy.',
    ),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Save research policy' }));
  await vi.waitFor(() => {
    const call = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith('/shadow-automation/policy') &&
        init?.method === 'PUT',
    );
    const body = JSON.parse(String(call?.[1]?.body));
    expect(body.simulation_validation).toMatchObject({
      enabled: true,
      initial_cash: '500000',
      authorization:
        'authorize_bounded_independent_research_simulation_without_account_publication_trade_or_capital_authority',
      statistical_policy: { decision_checkpoint: '2026-12-12' },
    });
  });
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input).includes('/automatic-publication-policy') &&
        init?.method === 'PUT',
    ),
  ).toBe(false);
});

test('keeps unavailable automated research separate from paused policy and zero usage, then retries the read', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  window.localStorage.setItem('karkinos.locale', 'en');
  let attempts = 0;
  let resolveFirst!: (response: Response) => void;
  const firstRead = new Promise<Response>((resolve) => {
    resolveFirst = resolve;
  });
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      if (
        String(input).endsWith('/api/ai/strategy-research/shadow-automation')
      ) {
        attempts += 1;
        return attempts === 1 ? firstRead : jsonResponse(status);
      }
      if (String(input).endsWith('/api/strategy-promotion/states'))
        return jsonResponse([]);
      throw new Error(`Unexpected request: ${String(input)}`);
    }),
  );
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );
  expect(
    await screen.findByText('Reading saved automated research…'),
  ).toBeTruthy();
  expect(screen.queryByText('Clear')).toBeNull();
  expect(screen.queryByText('Paused')).toBeNull();
  expect(screen.queryByText('0 / 10')).toBeNull();
  expect(
    screen.queryByRole('button', { name: 'Save research policy' }),
  ).toBeNull();
  resolveFirst(jsonResponse({ detail: 'unavailable' }, 503));
  expect(
    await screen.findByText('Automated research status could not be loaded.'),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  expect(await screen.findByText('2 / 10')).toBeTruthy();
  expect(attempts).toBe(2);
});

test('shows the next off-peak window and disables manual run during peak', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
      return jsonResponse({
        ...status,
        provider_call_window: {
          ...status.provider_call_window,
          status: 'deferred_for_provider_off_peak',
          pricing_period: 'peak',
          failure_code: 'deepseek_peak_pricing_window',
          evaluated_at: '2026-08-11T16:00:00+08:00',
          next_eligible_at: '2026-08-11T18:00:00+08:00',
        },
      });
    }
    if (url.endsWith('/api/strategy-promotion/states')) {
      return jsonResponse([]);
    }
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(await screen.findByText('Deferred to off-peak')).toBeTruthy();
  expect(
    screen.getByText('Next eligible: 2026-08-11T18:00:00+08:00'),
  ).toBeTruthy();
  expect(
    (
      screen.getByRole('button', {
        name: 'Check and schedule research',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
});

test('selects current candidates with one full evidence inspector', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const baseCandidate = status.candidates[0];
  const candidates = Array.from({ length: 5 }, (_, index) => ({
    ...baseCandidate,
    candidate_id: 'candidate-' + (index + 1),
    draft_id: 'draft-' + (index + 1),
    updated_at: '2026-08-11T08:0' + index + ':00Z',
    comparison: {
      ...baseCandidate.comparison,
      economic_hypothesis: 'Candidate hypothesis ' + (index + 1),
      iteration_lineage: {
        ...baseCandidate.comparison.iteration_lineage,
        iteration_number: index + 1,
      },
    },
  }));
  const multiCandidateStatus = {
    ...status,
    candidates,
    daily_new_candidate_winner_id: 'candidate-5',
    daily_winner_candidate_id: 'candidate-5',
    daily_selections: status.daily_selections.map((selection) => ({
      ...selection,
      winner_candidate_id: 'candidate-5',
    })),
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(multiCandidateStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      throw new Error('Unexpected request: ' + url);
    }),
  );
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  const selector = await screen.findByRole('combobox', {
    name: 'Current research candidates',
  });
  expect(within(selector).getAllByRole('option')).toHaveLength(5);
  expect(screen.getAllByTestId('shadow-research-candidate')).toHaveLength(1);
  expect(
    (screen.getByTestId('research-source-disclosure') as HTMLDetailsElement)
      .open,
  ).toBe(false);
  expect(
    (screen.getByTestId('research-automation-disclosure') as HTMLDetailsElement)
      .open,
  ).toBe(false);
  expect(
    within(screen.getByTestId('shadow-research-candidate')).getByRole(
      'heading',
      { name: 'Research backtest results' },
    ),
  ).toBeTruthy();
  expect(
    screen.getByTestId('shadow-research-candidate-inspector').textContent,
  ).toContain('Candidate hypothesis 5');

  fireEvent.change(selector, { target: { value: 'candidate-1' } });
  expect(
    screen.getByTestId('shadow-research-candidate-inspector').textContent,
  ).toContain('Candidate hypothesis 1');
  expect(screen.getAllByTestId('shadow-research-candidate')).toHaveLength(1);
});

test('shows old/new OOS evidence and records only an explicit paper-shadow approval', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(status);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      if (url.includes('/paper-shadow-approvals') && init?.method === 'POST') {
        return jsonResponse({ target_stage: 'paper_shadow' }, 201);
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(
    await screen.findByRole('heading', {
      name: 'Research candidates',
    }),
  ).toBeTruthy();
  expect(await screen.findByText('Current baseline')).toBeTruthy();
  expect(screen.getByText('New candidate')).toBeTruthy();
  const candidateInspector = screen.getByTestId(
    'shadow-research-candidate-inspector',
  );
  expect(candidateInspector.textContent).toContain(
    'A slower trend filter reduces churn.',
  );
  expect(candidateInspector.textContent).toContain(
    'Account-qualified promotion winner',
  );
  expect(candidateInspector.textContent).toContain('Sequential round 1/5');
  expect(screen.getByText('Verified')).toBeTruthy();
  expect(
    screen.getByText('Today provider calls').parentElement?.textContent,
  ).toContain('1');
  expect(
    screen.getByText(/Last provider call: .*research market date: 2026-08-11/),
  ).toBeTruthy();
  expect(screen.getByText('More regimes are needed.')).toBeTruthy();
  const oos = screen.getByRole('row', { name: /Mean \/ worst OOS/ });
  expect(
    within(oos)
      .getAllByRole('cell')
      .map((cell) => cell.textContent),
  ).toEqual(['4.0% / 1.0%', '2.0% / -1.0%']);
  const approveButton = screen.getByRole('button', {
    name: 'Approve for paper/shadow only',
  }) as HTMLButtonElement;
  expect(approveButton.disabled).toBe(true);

  fireEvent.change(screen.getByLabelText('Human review note'), {
    target: { value: 'Reviewed cost, drawdown, OOS, and critique.' },
  });
  fireEvent.click(
    screen.getByText(
      'I reviewed the baseline comparison, costs, rolling OOS, risks and critique. Approve this candidate for paper/shadow research only.',
    ),
  );
  expect(approveButton.disabled).toBe(false);
  fireEvent.click(approveButton);

  await vi.waitFor(() => {
    const approvalCall = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('/paper-shadow-approvals'),
    );
    expect(approvalCall).toBeTruthy();
    const body = JSON.parse(String(approvalCall?.[1]?.body));
    expect(body.confirmation).toBe(
      'approve_evidence_bound_candidate_for_paper_shadow_only_without_production_or_trade_authority',
    );
    expect(body.approved_by).toBe('human:owner');
  });
  await vi.waitFor(() => {
    expect(queryClient.isMutating()).toBe(0);
    expect(queryClient.isFetching()).toBe(0);
  });
});

test('displays clear error on candidate card when paper-shadow approval fails', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(status);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      if (url.includes('/paper-shadow-approvals') && init?.method === 'POST') {
        return jsonResponse(
          { detail: 'daily_strategy_operating_constraints_candidate_mismatch' },
          422,
        );
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(
    await screen.findByRole('heading', {
      name: 'Research candidates',
    }),
  ).toBeTruthy();
  expect(await screen.findByText('Current baseline')).toBeTruthy();

  const approveButton = screen.getByRole('button', {
    name: 'Approve for paper/shadow only',
  }) as HTMLButtonElement;
  expect(approveButton.disabled).toBe(true);

  fireEvent.change(screen.getByLabelText('Human review note'), {
    target: { value: 'Reviewed cost, drawdown, OOS, and critique.' },
  });
  fireEvent.click(
    screen.getByText(
      'I reviewed the baseline comparison, costs, rolling OOS, risks and critique. Approve this candidate for paper/shadow research only.',
    ),
  );
  expect(approveButton.disabled).toBe(false);
  fireEvent.click(approveButton);

  await vi.waitFor(() => {
    const approvalCall = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('/paper-shadow-approvals'),
    );
    expect(approvalCall).toBeTruthy();
  });
  await vi.waitFor(() => {
    expect(queryClient.isMutating()).toBe(0);
  });

  const alert = screen.getByRole('alert');
  expect(alert).toBeTruthy();
  expect(alert.textContent).toContain(
    'daily_strategy_operating_constraints_candidate_mismatch',
  );
});

test('preserves the research cutoff and requires paired final holdout dates when saving authorization', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const disabledStatus = {
    ...status,
    policy: {
      ...status.policy,
      enabled: false,
      authorization_recorded: false,
      research_end_date: '2026-10-02',
      sealed_end_date: '2026-11-30',
    },
  };
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (
        url.endsWith('/api/ai/strategy-research/shadow-automation/policy') &&
        init?.method === 'PUT'
      ) {
        return jsonResponse({ ...status.policy, enabled: true });
      }
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(disabledStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  await screen.findByDisplayValue(
    'Improve the persisted baseline without increasing risk.',
  );
  expect(
    (screen.getByLabelText('Research cutoff (optional)') as HTMLInputElement)
      .value,
  ).toBe('2026-10-02');
  const holdoutEnd = screen.getByLabelText(
    'Final holdout end (optional)',
  ) as HTMLInputElement;
  expect(holdoutEnd.value).toBe('2026-11-30');
  fireEvent.change(holdoutEnd, { target: { value: '' } });
  expect(screen.getByRole('alert').textContent).toContain('Set both dates');
  expect(
    screen
      .getByRole('button', { name: 'Save research policy' })
      .hasAttribute('disabled'),
  ).toBe(true);
  fireEvent.change(holdoutEnd, { target: { value: '2026-12-31' } });
  fireEvent.click(screen.getByLabelText('Enable recurring research'));
  fireEvent.click(
    await screen.findByText(
      'I have reviewed the scope above and authorize this research policy.',
    ),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Save research policy' }));

  await vi.waitFor(() => {
    const policyCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith(
          '/api/ai/strategy-research/shadow-automation/policy',
        ) && init?.method === 'PUT',
    );
    expect(policyCall).toBeTruthy();
    const body = JSON.parse(String(policyCall?.[1]?.body));
    expect(body.enabled).toBe(true);
    expect(body.research_end_date).toBe('2026-10-02');
    expect(body.sealed_end_date).toBe('2026-12-31');
    expect(body.max_candidates_per_run).toBe(5);
    expect(body.max_provider_calls_per_market_date).toBe(10);
    expect(body.daily_token_budget).toBeNull();
    expect(body.token_budget_mode).toBe('unbounded_daily');
    expect(body.research_capital_mode).toBe('normalized_notional');
    expect(body.require_complete_account_evidence).toBe(false);
    expect(body.confirmation).toBe(
      'authorize_five_sequential_after_close_deepseek_normalized_notional_strategy_research_without_account_strategy_trade_or_capital_authority',
    );
  });
});

test('manual run and policy pause preserve the unbounded token policy', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  let runAttempt = 0;
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (
        url.endsWith('/api/ai/strategy-research/shadow-automation/run') &&
        init?.method === 'POST'
      ) {
        runAttempt += 1;
        return jsonResponse(
          {
            schema_version: 'karkinos.ai.shadow_research_job_scheduler.v1',
            status: runAttempt === 1 ? 'enqueued' : 'blocked',
            failure_code:
              runAttempt === 1 ? null : 'deepseek_provider_not_configured',
            ...(runAttempt === 1
              ? { available_at: '2026-08-12T18:00:00+08:00' }
              : {}),
            provider_call_performed: false,
            broker_order_created: false,
            execution_authority_granted: false,
            capital_authority_granted: false,
          },
          202,
        );
      }
      if (
        url.endsWith('/api/ai/strategy-research/shadow-automation/policy') &&
        init?.method === 'PUT'
      ) {
        return jsonResponse({ ...status.policy, enabled: false });
      }
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(status);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  const runButton = (await screen.findByRole('button', {
    name: 'Check and schedule research',
  })) as HTMLButtonElement;
  await vi.waitFor(() => expect(runButton.disabled).toBe(false));
  const question = screen.getByLabelText('Standing research question');
  fireEvent.change(question, {
    target: { value: 'An unsaved research question' },
  });
  expect(runButton.disabled).toBe(true);
  expect(
    screen.getByText(
      'Unsaved changes. Confirm and save the policy before running.',
    ),
  ).toBeTruthy();
  fireEvent.click(runButton);
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        String(input).endsWith('/shadow-automation/run') &&
        init?.method === 'POST',
    ),
  ).toBe(false);
  fireEvent.change(question, {
    target: { value: status.policy.research_question },
  });
  expect(runButton.disabled).toBe(false);
  fireEvent.click(runButton);
  await vi.waitFor(() => {
    expect(
      fetchMock.mock.calls.some(
        ([input, init]) =>
          String(input).endsWith(
            '/api/ai/strategy-research/shadow-automation/run',
          ) && init?.method === 'POST',
      ),
    ).toBe(true);
  });

  await screen.findByText('Research queued');
  expect(
    screen.getByText('A queued receipt does not mean the model has run.'),
  ).toBeTruthy();
  expect(screen.getByText(/Scheduled for/)).toBeTruthy();
  await vi.waitFor(() => expect(runButton.disabled).toBe(false));
  fireEvent.click(runButton);
  await screen.findByText(
    /Research was not started. DeepSeek is not enabled or configured./,
  );
  expect(screen.queryByText('Research queued')).toBeNull();
  await vi.waitFor(() => expect(runButton.disabled).toBe(false));

  fireEvent.click(screen.getByLabelText('Enable recurring research'));
  expect(screen.getByText('Saved policy · Authorized')).toBeTruthy();
  expect(runButton.disabled).toBe(true);
  fireEvent.click(
    screen.getByText('I confirm pausing recurring AI strategy research.'),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Save research policy' }));

  await vi.waitFor(() => {
    const policyCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith(
          '/api/ai/strategy-research/shadow-automation/policy',
        ) && init?.method === 'PUT',
    );
    expect(policyCall).toBeTruthy();
    const body = JSON.parse(String(policyCall?.[1]?.body));
    expect(body.enabled).toBe(false);
    expect(body.daily_token_budget).toBeNull();
    expect(body.token_budget_mode).toBe('unbounded_daily');
    expect(body.confirmation).toBe(
      'pause_after_close_ai_strategy_research_without_changing_trading_authority',
    );
  });
  await vi.waitFor(() => {
    expect(queryClient.isMutating()).toBe(0);
    expect(queryClient.isFetching()).toBe(0);
  });
});

test('blocks an enabled legacy partial policy until five sequential rounds are saved', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const partialPolicyStatus = {
    ...status,
    policy: {
      ...status.policy,
      max_provider_calls_per_market_date: 2,
      daily_token_budget: 450560,
      token_budget_mode: 'legacy_bounded_daily',
      max_candidates_per_run: 1,
    },
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(partialPolicyStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(
    await screen.findByText(/Enabled research is blocked until/),
  ).toBeTruthy();
  const runButton = screen.getByRole('button', {
    name: 'Check and schedule research',
  }) as HTMLButtonElement;
  expect(runButton.disabled).toBe(true);
});

test('requires explicit normalized-notional reauthorization for an account-bound policy', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const accountBoundStatus = {
    ...status,
    policy: {
      ...status.policy,
      schema_version: 'karkinos.ai.shadow_research_policy.v3',
      research_capital_mode: 'account_bound',
      require_complete_account_evidence: true,
    },
  };
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (
        url.endsWith('/api/ai/strategy-research/shadow-automation/policy') &&
        init?.method === 'PUT'
      ) {
        return jsonResponse(status.policy);
      }
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(accountBoundStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(
    await screen.findByText(/persisted policy is legacy account-bound/),
  ).toBeTruthy();
  expect(
    screen.getByRole('button', { name: 'Check and schedule research' }),
  ).toHaveProperty('disabled', true);

  fireEvent.click(
    screen.getByText(
      'I have reviewed the scope above and authorize this research policy.',
    ),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Save research policy' }));

  await vi.waitFor(() => {
    const policyCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).endsWith(
          '/api/ai/strategy-research/shadow-automation/policy',
        ) && init?.method === 'PUT',
    );
    expect(policyCall).toBeTruthy();
    const body = JSON.parse(String(policyCall?.[1]?.body));
    expect(body.research_capital_mode).toBe('normalized_notional');
    expect(body.require_complete_account_evidence).toBe(false);
    expect(body.confirmation).toBe(
      'authorize_five_sequential_after_close_deepseek_normalized_notional_strategy_research_without_account_strategy_trade_or_capital_authority',
    );
  });
});

test('keeps the current strategy while blocking promotion without a verified new winner', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const noWinnerStatus = {
    ...status,
    daily_new_candidate_winner_id: null,
    daily_winner_candidate_id: null,
    research_outcome: {
      status: 'no_new_candidate_current_strategy_unchanged',
      new_candidate_winner_id: null,
      incumbent_strategy_policy:
        'leave_current_human_approved_strategy_unchanged',
      incumbent_strategy_state_changed: false,
      daily_trading_decision_status: 'not_evaluated',
      implies_daily_trading_no_action: false,
    },
    daily_selections: status.daily_selections.map((selection) => ({
      ...selection,
      status: 'no_selection',
      winner_candidate_id: null,
      blockers: ['no_candidate_passed_advancement_gate'],
    })),
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(noWinnerStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([]);
      }
      throw new Error(`Unexpected request: ${url}`);
    }),
  );
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(
    (await screen.findByTestId('shadow-research-candidate-inspector'))
      .textContent,
  ).toContain('A slower trend filter reduces churn.');
  expect(
    screen.getByText('No complete normalized research recommendation'),
  ).toBeTruthy();
  expect(screen.getByText(/No new winner means no new promotion/)).toBeTruthy();
  expect(
    screen.getByText(
      'This candidate passed its own gate but is not the verified new-candidate winner, so public paper/shadow approval remains blocked.',
    ),
  ).toBeTruthy();
  expect(
    screen.queryByRole('button', {
      name: 'Approve for paper/shadow only',
    }),
  ).toBeNull();
});

test('pauses an approved candidate through the canonical lifecycle state', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const approvedStatus = {
    ...status,
    candidates: status.candidates.map((candidate) => ({
      ...candidate,
      promotion_status: 'paper_shadow_approved',
    })),
  };
  let promotionStage = 'paper_shadow';
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(approvedStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([
          {
            strategy_id: 'ai_formula_shadow:candidate-1',
            stage: promotionStage,
            gate_status:
              promotionStage === 'paper_shadow'
                ? 'paper_shadow_enabled'
                : 'paused',
            live_like_enabled: false,
          },
        ]);
      }
      if (
        url.endsWith(
          '/api/strategy-promotion/ai_formula_shadow%3Acandidate-1/lifecycle',
        ) &&
        init?.method === 'POST'
      ) {
        promotionStage = 'paused';
        return jsonResponse({
          strategy_id: 'ai_formula_shadow:candidate-1',
          stage: 'paused',
          gate_status: 'paused',
          live_like_enabled: false,
        });
      }
      if (url.includes('/paper-shadow-approvals') && init?.method === 'POST') {
        promotionStage = 'paper_shadow';
        return jsonResponse({ target_stage: 'paper_shadow' }, 201);
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(
    (await screen.findByTestId('shadow-research-candidate-inspector'))
      .textContent,
  ).toContain('Publication recorded; current source unverified');
  const pauseButton = screen.getByRole('button', {
    name: 'Pause / revoke paper-shadow',
  }) as HTMLButtonElement;
  expect(pauseButton.disabled).toBe(true);

  fireEvent.change(screen.getByLabelText('Pause / revocation reason'), {
    target: { value: 'Observed a paper/shadow divergence.' },
  });
  fireEvent.click(
    screen.getByText(
      'I confirm pausing this exact candidate. Existing approval remains auditable, but new tickets must fail closed until a new explicit review.',
    ),
  );
  expect(pauseButton.disabled).toBe(false);
  fireEvent.click(pauseButton);

  await vi.waitFor(() => {
    const pauseCall = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('ai_formula_shadow%3Acandidate-1/lifecycle'),
    );
    expect(pauseCall).toBeTruthy();
    expect(JSON.parse(String(pauseCall?.[1]?.body))).toEqual({
      target_stage: 'paused',
      reason: 'Observed a paper/shadow divergence.',
      actor: 'human:owner',
      confirmation:
        'pause_or_retire_strategy_without_execution_or_capital_authority',
    });
  });
  expect(await screen.findByText('Paper/shadow paused / revoked')).toBeTruthy();
  expect(
    screen.queryByRole('button', { name: 'Pause / revoke paper-shadow' }),
  ).toBeNull();

  const reapproveButton = screen.getByRole('button', {
    name: 'Re-review for paper/shadow',
  }) as HTMLButtonElement;
  expect(reapproveButton.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Human review note'), {
    target: { value: 'Re-reviewed after the explicit pause.' },
  });
  fireEvent.click(
    screen.getByText(
      'I reviewed the baseline comparison, costs, rolling OOS, risks and critique. Approve this candidate for paper/shadow research only.',
    ),
  );
  fireEvent.click(reapproveButton);
  await vi.waitFor(() => {
    const approvalCalls = fetchMock.mock.calls.filter(([input]) =>
      String(input).includes('/paper-shadow-approvals'),
    );
    expect(approvalCalls).toHaveLength(1);
    const body = JSON.parse(String(approvalCalls[0]?.[1]?.body));
    expect(body.notes).toBe('Re-reviewed after the explicit pause.');
    expect(body.confirmation).toBe(
      'approve_evidence_bound_candidate_for_paper_shadow_only_without_production_or_trade_authority',
    );
  });
  await vi.waitFor(() => expect(queryClient.isMutating()).toBe(0));
  await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0));
  expect(
    (await screen.findByTestId('shadow-research-candidate-inspector'))
      .textContent,
  ).toContain('Publication recorded; current source unverified');
});

test('renders critique evolution timeline and strategy lab clone link for candidates', async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
      return jsonResponse(status);
    }
    if (url.endsWith('/api/strategy-promotion/states')) {
      return jsonResponse([]);
    }
    return jsonResponse({});
  });
  vi.stubGlobal('fetch', fetchMock);

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  render(
    <QueryClientProvider client={queryClient}>
      <PreferencesProvider>
        <ShadowResearchPanel />
      </PreferencesProvider>
    </QueryClientProvider>,
  );

  // Check clone link to Strategy Lab
  const cloneLink = await screen.findByTestId('shadow-research-clone-backtest');
  expect(cloneLink).toBeTruthy();
  expect(cloneLink.getAttribute('href')).toContain(
    '/backtest?strategy=draft-1',
  );

  // Check Critique Evolution Timeline
  const timeline = await screen.findByTestId('critique-evolution-timeline');
  expect(timeline).toBeTruthy();
  expect(timeline.textContent).toContain('Recorded critique and iteration');
  expect(timeline.textContent).not.toContain('Self-healing converged');
  expect(timeline.textContent).not.toContain('Schema validation passed');
  expect(timeline.textContent).toContain('Sharpe: +0.60');
  expect(timeline.textContent).toContain('Return: +7.0%');
});

test.each(['registry', 'raw_report'] as const)(
  'keeps withdrawn evidence out of current metrics through %s',
  async (source) => {
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    window.localStorage.setItem('karkinos.locale', 'en');
    const invalidation = {
      status: 'invalidated',
      reason: 'Recorded curve contradicted fills.',
    };
    const candidate = status.candidates[0];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation'))
        return jsonResponse({
          ...status,
          candidates: [
            {
              ...candidate,
              candidate_result_id: 8,
              evidence_invalidation:
                source === 'registry' ? invalidation : null,
              comparison: {
                ...candidate.comparison,
                candidate:
                  source === 'registry'
                    ? candidate.comparison.candidate
                    : undefined,
              },
            },
          ],
        });
      if (url === '/api/backtest/results/8')
        return jsonResponse({
          ...candidateSourceReport(8),
          evidence_invalidation: invalidation,
        });
      if (url.endsWith('/api/strategy-promotion/states'))
        return jsonResponse([]);
      throw new Error('Unexpected request: ' + url);
    });
    vi.stubGlobal('fetch', fetchMock);
    const queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    render(
      <PreferencesProvider>
        <QueryClientProvider client={queryClient}>
          <ShadowResearchPanel />
        </QueryClientProvider>
      </PreferencesProvider>,
    );
    expect(
      await screen.findByText(
        'Source backtest evidence was withdrawn from current research. The historical report remains accessible.',
      ),
    ).toBeTruthy();
    const results = screen.getByLabelText('Research backtest results');
    expect(
      within(results).queryByLabelText('Source report metrics'),
    ).toBeNull();
    expect(within(results).queryByRole('table')).toBeNull();
    const review = screen.getByTestId(
      'critique-evolution-timeline',
    ).textContent;
    expect(review).not.toContain('Sharpe: +0.60');
    expect(review).not.toContain('Return: +7.0%');
    expect(
      screen.queryByRole('button', { name: 'Approve for paper/shadow only' }),
    ).toBeNull();
    expect(within(results).getByRole('link').getAttribute('href')).toBe(
      '/backtest?id=8',
    );
    expect(
      fetchMock.mock.calls.some(
        ([input]) => String(input) === '/api/backtest/results/8',
      ),
    ).toBe(source === 'raw_report');
    if (source === 'registry')
      expect(
        within(screen.getByTestId('strategy-champion-spotlight')).getByText(
          'No source-bound research selection is available.',
        ),
      ).toBeTruthy();
  },
);

test('reinstates a previously verified champion strategy when experimental challenger is withdrawn or paused', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const candidate = status.candidates[0];
  const pausedChampionStatus = {
    ...status,
    candidates: [
      {
        ...candidate,
        candidate_id: 'champion-1',
        draft_id: 'draft-champ-1',
        promotion_status: 'paper_shadow_approved' as const,
      },
    ],
  };
  let promotionStage = 'paused';
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(pausedChampionStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([
          {
            strategy_id: 'ai_formula_shadow:champion-1',
            stage: promotionStage,
            gate_status:
              promotionStage === 'paper_shadow'
                ? 'paper_shadow_enabled'
                : 'paused',
            live_like_enabled: false,
          },
        ]);
      }
      if (
        url.endsWith(
          '/api/strategy-promotion/ai_formula_shadow%3Achampion-1/reinstate',
        ) &&
        init?.method === 'POST'
      ) {
        promotionStage = 'paper_shadow';
        return jsonResponse({
          strategy_id: 'ai_formula_shadow:champion-1',
          stage: 'paper_shadow',
          gate_status: 'paper_shadow_enabled',
          live_like_enabled: false,
        });
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  expect(
    (await screen.findByTestId('shadow-research-candidate-inspector'))
      .textContent,
  ).toContain('Verified champion reinstatement');

  const reinstateButton = screen.getByTestId(
    'reinstate-candidate-button',
  ) as HTMLButtonElement;
  expect(reinstateButton.disabled).toBe(true);

  fireEvent.change(screen.getByTestId('reinstatement-reason-input'), {
    target: { value: 'Challenger withdrawn; restoring incumbent champion.' },
  });
  fireEvent.click(screen.getByTestId('reinstatement-confirmation-checkbox'));
  expect(reinstateButton.disabled).toBe(false);

  fireEvent.click(reinstateButton);

  await vi.waitFor(() => {
    const reinstateCall = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('ai_formula_shadow%3Achampion-1/reinstate'),
    );
    expect(reinstateCall).toBeTruthy();
    expect(JSON.parse(String(reinstateCall?.[1]?.body))).toEqual({
      reason: 'Challenger withdrawn; restoring incumbent champion.',
      actor: 'human:owner',
      confirmation:
        'reinstate_verified_strategy_to_paper_shadow_without_execution_or_capital_authority',
    });
  });

  expect(
    await screen.findByText('Authorized · Paper simulation active'),
  ).toBeTruthy();
  expect(screen.queryByTestId('candidate-reinstate-form')).toBeNull();
});

test('displays fail-closed alert when reinstatement request is rejected by promotion gate', async () => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const candidate = status.candidates[0];
  const pausedChampionStatus = {
    ...status,
    candidates: [
      {
        ...candidate,
        candidate_id: 'champion-conflict',
        draft_id: 'draft-champ-conflict',
        promotion_status: 'paper_shadow_approved' as const,
      },
    ],
  };
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/ai/strategy-research/shadow-automation')) {
        return jsonResponse(pausedChampionStatus);
      }
      if (url.endsWith('/api/strategy-promotion/states')) {
        return jsonResponse([
          {
            strategy_id: 'ai_formula_shadow:champion-conflict',
            stage: 'paused',
            gate_status: 'paused',
            live_like_enabled: false,
          },
        ]);
      }
      if (
        url.endsWith(
          '/api/strategy-promotion/ai_formula_shadow%3Achampion-conflict/reinstate',
        ) &&
        init?.method === 'POST'
      ) {
        return jsonResponse(
          { detail: 'missing readiness requirements for reinstatement' },
          409,
        );
      }
      throw new Error(`Unexpected request: ${url}`);
    },
  );
  vi.stubGlobal('fetch', fetchMock);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  render(
    <PreferencesProvider>
      <QueryClientProvider client={queryClient}>
        <ShadowResearchPanel />
      </QueryClientProvider>
    </PreferencesProvider>,
  );

  await screen.findByTestId('candidate-reinstate-form');
  fireEvent.change(screen.getByTestId('reinstatement-reason-input'), {
    target: { value: 'Attempting invalid champion reinstatement.' },
  });
  fireEvent.click(screen.getByTestId('reinstatement-confirmation-checkbox'));
  fireEvent.click(screen.getByTestId('reinstate-candidate-button'));

  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain(
    'missing readiness requirements for reinstatement',
  );
});
