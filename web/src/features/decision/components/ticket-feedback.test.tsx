import '@testing-library/jest-dom/vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import { TicketFeedback } from './ticket-feedback';

afterEach(() => vi.unstubAllGlobals());

function feedback() {
  const request = vi.fn(
    async (_url: string, _options: RequestInit) =>
      new Response(JSON.stringify({ target_binding_valid: true })),
  );
  vi.stubGlobal('fetch', request);
  const client = new QueryClient();
  client.setQueryData(['decision', 'recommendation-scorecard'], {});
  render(
    <QueryClientProvider client={client}>
      <TicketFeedback
        day="2026-09-24"
        signalId={41}
        locale="zh"
        review={{
          plan: {
            quantity: 400,
            limit_price: '22',
            gross_amount: '8800',
            estimated_fee: '5',
          },
          actual: { status: 'no_linked_record' },
          broker_suggestions: [
            {
              quantity: 100,
              price: '21.902',
              occurred_at: '2026-09-24T10:35:00+08:00',
              row_fingerprint: 'fixture-row-01',
            },
          ],
        }}
        target={{
          target_fingerprint: 'evidence',
          ticket_fingerprint: 'ticket',
          previous_review_id: 'previous',
          allow_skip: true,
        }}
      />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText('记录实际操作'));
  return { request, client };
}

test('broker suggestions require a human decision and a partial quantity below the plan', async () => {
  const { request, client } = feedback();
  const save = screen.getByRole('button', { name: '确认保存反馈' });
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: /10:35/ }));
  expect(screen.getByLabelText('实际成交均价')).toHaveValue('21.902');
  expect(request).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('反馈说明'), {
    target: { value: 'Partial lot confirmed' },
  });
  const input = screen.getByRole('spinbutton');
  fireEvent.change(input, { target: { value: '400' } });
  expect(save).toBeDisabled();
  fireEvent.change(input, { target: { value: '100' } });
  fireEvent.click(save);
  await waitFor(() =>
    expect(
      client.getQueryState(['decision', 'recommendation-scorecard'])
        ?.isInvalidated,
    ).toBe(true),
  );
  expect(request).toHaveBeenCalledTimes(1);
  const [url, options] = request.mock.calls[0];
  expect(url).toBe('/api/signals/journal/41/review');
  expect(JSON.parse(String(options.body))).toMatchObject({
    expected_target_fingerprint: 'evidence',
    user_decision: 'acted',
    outcome: 'inconclusive',
    ticket_feedback: {
      status: 'partial',
      quantity: 100,
      average_price: '21.902',
      total_fee: null,
      previous_review_id: 'previous',
      report_date: '2026-09-24',
      ticket_fingerprint: 'ticket',
    },
  });
});

test('switching to skipped drops all fill fields and requires a reason', async () => {
  const { request } = feedback();
  fireEvent.click(screen.getByRole('button', { name: /10:35/ }));
  fireEvent.change(screen.getByRole('combobox'), {
    target: { value: 'not_executed' },
  });
  const save = screen.getByRole('button', { name: '确认保存反馈' });
  expect(save).toBeDisabled();
  fireEvent.change(screen.getByLabelText('未执行原因'), {
    target: { value: 'Limit never reached' },
  });
  fireEvent.click(save);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  const payload = JSON.parse(String(request.mock.calls[0][1].body));
  expect(payload.outcome).toBe('not_executed');
  expect(payload.ticket_feedback).toEqual({
    status: 'not_executed',
    previous_review_id: 'previous',
    report_date: '2026-09-24',
    ticket_fingerprint: 'ticket',
  });
});
