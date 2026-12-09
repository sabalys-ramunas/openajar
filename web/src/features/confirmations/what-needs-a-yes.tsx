/**
 * What needs a yes: one setting, read as yesterday's day it shapes. Pick where (everywhere, or one
 * business), then each thing that can stop for a person shows its strength by name. A business can
 * ask for more than everywhere else and never less, so choosing one lifts the floor.
 */
import { Link, useParams } from '@tanstack/react-router';
import { Card } from '@/components/ui/card';
import { ArrowRight, RotateCcw } from 'lucide-react';
import { useMemo, useRef, useState } from 'react';
import { useAccess, useConfirmation, useSetConfirmation, useWorkspaces } from '@/api/hooks';
import { isCancelled } from '@/api/http';
import type { ConfirmationView, ConfirmRow, Workspace } from '@/api/types';
import { AgentMark } from '@/components/brand/identity';
import { Button } from '@/components/ui/button';
import { Select } from '@/components/ui/select';
import { InlineError, QueryView, Skeleton } from '@/components/ui/states';
import { Switch } from '@/components/ui/toggle';
import { describeError } from '@/lib/errors';
import { cn } from '@/lib/cn';
import { timeAgo } from '@/lib/format';
import type { Rung, Rungs } from '@/lib/confirm';
import { businessRungs, FLOORS, ROWS, rungIndex, rungsOf, RUNG_WORDS, shapeOf, withBusinessRung, withRung } from '@/lib/confirm';
import { SettingsHeader } from '@/features/settings/page';
import { DaySummary } from './day-shape';
import { YesRows } from './ladder';
import './confirmations.css';
import { switched, toastChange } from '@/components/ui/toast';

const CHANGED_BY = { commit: 'confirmation.update', marked: 'confirmation.update', after_untrusted: 'confirmation.money', pay: 'confirmation.money', irreversible: 'confirmation.money' } as const;

const EVERYWHERE = 'everywhere';

/** What the row really did on the day, in the words of what happened; null when nothing did. */
function seenOn(view: ConfirmationView, row: ConfirmRow, business: string | null): string | null {
  const mine = <T extends { business: string }>(items: T[]) => (business ? items.filter((item) => item.business === business) : items);
  if (row === 'commit') {
    const count = mine(view.day.ticks).filter((tick) => tick.kind === 'commit').length;
    return count ? `Yesterday: ${count} of these` : null;
  }
  const stops = mine(view.day.stops).filter((stop) => stop.row === row);
  const [first] = stops;
  if (!first) return null;
  return `Yesterday: ${first.title}${stops.length > 1 ? `, and ${stops.length - 1} more` : ''}`;
}

function ChatAnswers({ view, canChange, busy, onChange }: { view: ConfirmationView; canChange: boolean; busy: boolean; onChange: (on: boolean) => void }) {
  const on = view.setting.chat;
  return (
    <Card role="region" aria-label="Answers in chat" className="grid gap-4 px-6 py-5">
      <div className="flex items-start gap-6">
        <div className="min-w-0 flex-1">
          <h3 className="text-section-title">Answers in chat</h3>
          <p className="mt-1 max-w-[56ch] text-secondary text-pretty text-muted">
            {on
              ? "A yes and a no in your chat app, in words openajar wrote. Never for money, what can't be undone, or after outside words."
              : 'A yes in a chat counts for nothing now. A chat can still say no.'}
          </p>
        </div>
        <Switch aria-label="Let people answer in chat" aria-disabled={busy || !canChange || undefined} checked={on} onCheckedChange={(next) => !busy && canChange && onChange(next)} className="relative mt-1 aria-disabled:opacity-50" />
      </div>
      {on && view.clients.length > 0 ? (
        <ul className="grid gap-2 border-t border-line pt-4 sm:grid-cols-2">
          {view.clients.map((client) => (
            <li key={client.name} className="flex min-w-0 items-center gap-3">
              <AgentMark principal={{ kind: 'agent', id: client.agent, thread: null }} name={client.name} size={24} />
              <span className="min-w-0 text-secondary">
                <span className="block truncate font-medium">{client.name}</span>
                <span className="tabular block truncate text-faint">
                  {client.answers} answers, last {timeAgo(client.last_at).toLowerCase()}
                </span>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </Card>
  );
}

/** Beside yesterday: what pointing at a step would do to a day like it, or how far it is from the default. */
function noteFor(peeking: boolean, more: number, name: string | null): string {
  const where = name ? ` in ${name}` : '';
  if (peeking) {
    if (more === 0) return 'That would change how strong the yes is, and no more would stop.';
    return more > 0 ? `That would stop ${more} more for a person on a day like this${where}.` : `That would let ${-more} more go on their own on a day like this${where}.`;
  }
  return more > 0 ? `${more} more than the system default would stop.` : 'Point at a step below to see what it would change.';
}

interface HeadProps {
  canAny: boolean;
  where: string | null;
  places: { value: string; label: string; hint?: string }[];
  showReset: boolean;
  onWhere: (where: string | null) => void;
  onReset: () => void;
}

/** The card's head: what it is, where it applies, and the way back to the default. */
function YesHead({ canAny, where, places, showReset, onWhere, onReset }: HeadProps) {
  const hint = !canAny ? 'An owner or admin can change this.' : where ? 'A business can ask for more than everywhere else, never less.' : 'Pick a step to change it.';
  return (
    <div className="grid gap-3 border-b border-line px-6 py-4">
      <div className="min-w-0">
        <h3 id="yes-grid-title" className="text-section-title">
          How strong a yes each thing needs
        </h3>
        <p className="mt-1 text-secondary text-faint">{hint}</p>
      </div>
      {places.length > 1 || showReset ? (
        <div className="flex flex-wrap items-center gap-3">
          {places.length > 1 ? <Select size="sm" aria-label="Where" className="w-full sm:w-56" value={where ?? EVERYWHERE} onValueChange={(next) => onWhere(next === EVERYWHERE ? null : next)} options={places} /> : null}
          {showReset ? (
            <Button size="sm" variant="ghost" icon={<RotateCcw className="size-4" />} onClick={onReset}>
              Back to the system default
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function Page({ org, view, workspaces }: { org: string; view: ConfirmationView; workspaces: Workspace[] }) {
  const access = useAccess(org);
  const set = useSetConfirmation(org);
  const [where, setWhere] = useState<string | null>(null);
  const [peek, setPeek] = useState<{ row: ConfirmRow; rung: Rung } | null>(null);
  const [said, setSaid] = useState<{ row: ConfirmRow | 'chat'; words: string; bad?: boolean } | null>(null);

  const orgRungs = useMemo(() => rungsOf(view.setting), [view.setting]);
  const system = useMemo(() => rungsOf(view.system), [view.system]);
  const rungsIn = (scope: string | null): Rungs => (scope ? businessRungs(view.setting, view.overlays[scope]) : orgRungs);
  const nameOf = (scope: string | null) => workspaces.find((item) => item.id === scope)?.name ?? null;
  const floorsIn = (scope: string | null): Record<ConfirmRow, Rung> => {
    const floors = { ...FLOORS };
    if (scope) for (const key of Object.keys(floors) as ConfirmRow[]) if (rungIndex(orgRungs[key]) > rungIndex(floors[key])) floors[key] = orgRungs[key];
    return floors;
  };

  // The day above is drawn for the place chosen: everywhere, or one business.
  const rungs = rungsIn(where);
  const seen = useMemo(() => {
    if (!peek) return rungs;
    const overlay = where ? view.overlays[where] : undefined;
    return { ...rungs, ...rungsOf(withRung({ ...view.setting, ...overlay }, peek.row, peek.rung)) };
  }, [peek, rungs, where, view.setting, view.overlays]);
  const shape = useMemo(() => shapeOf(view.day, seen, where), [view.day, seen, where]);
  const base = useMemo(() => shapeOf(view.day, peek ? rungs : system, where), [view.day, peek, rungs, system, where]);

  // The toast says what changed. Undo is there only when the change let more go on its own: putting it back
  // asks more again. A stronger yes is never undone from a toast (web/DESIGN.md, Forms).
  const latest = useRef(view);
  latest.current = view;
  const pick = (row: ConfirmRow, rung: Rung) => {
    setPeek(null);
    setSaid({ row, words: 'Telling your computers.' });
    const before = rungsIn(where)[row];
    const back = where ? { business: where, overlay: view.overlays[where] ?? {} } : null;
    const body = where ? { business: where, overlay: withBusinessRung(view.setting, view.overlays[where], row, rung) } : { setting: withRung(view.setting, row, rung) };
    const title = ROWS.find((item) => item.key === row)?.title ?? row;
    const only = where ? `, only in ${nameOf(where)}` : '';
    set.mutate(body, {
      onSuccess: () => {
        setSaid(null);
        toastChange({
          said: `${title}: ${RUNG_WORDS[rung].word.toLowerCase()}${only}`,
          undone: `${title}: ${RUNG_WORDS[before].word.toLowerCase()} again${only}`,
          undo: rungIndex(rung) < rungIndex(before) ? () => set.mutateAsync(back ?? { setting: withRung(latest.current.setting, row, before) }) : undefined,
        });
      },
      onError: (error) => setSaid(isCancelled(error) ? null : { row, words: `Back to the last saved choice. ${describeError(error)}`, bad: true }),
    });
  };

  const setChat = (on: boolean) => {
    set.mutate(
      { setting: { ...view.setting, chat: on } },
      {
        // On lets a yes in chat count, so Undo turns it off again; off is the stricter way and has no Undo.
        onSuccess: () => toastChange({ ...switched('Answers in chat', on), undo: on ? () => set.mutateAsync({ setting: { ...latest.current.setting, chat: false } }) : undefined }),
        onError: (error) => !isCancelled(error) && setSaid({ row: 'chat', words: describeError(error), bad: true }),
      },
    );
  };

  const isSystem = JSON.stringify(view.setting) === JSON.stringify(view.system);
  const name = nameOf(where);
  const note = noteFor(peek !== null, shape.stopped - base.stopped, name);
  const weak = (['pay', 'irreversible'] as const).some((row) => orgRungs[row] === 'signed_in');

  const canAny = access.can('confirmation.update');
  const places = [
    { value: EVERYWHERE, label: 'Everywhere' },
    ...workspaces.map((workspace) => ({ value: workspace.id, label: workspace.name, hint: Object.keys(view.overlays[workspace.id] ?? {}).length > 0 ? 'Asks for more' : undefined })),
  ];
  const scope = { id: where, name: name ?? 'Everywhere', rungs, floors: floorsIn(where) };
  const status = said && said.row !== 'chat' ? said.words : weak ? 'Lower than the system default: anyone signed in on an open laptop could say yes to money or what cannot be undone.' : null;

  return (
    <div className="grid gap-4">
      <DaySummary day={view.day} shape={shape} note={note} lit={peek?.rung ?? null} />
      <Card role="region" aria-labelledby="yes-grid-title" className="shadow-lift">
        <YesHead
          canAny={canAny}
          where={where}
          places={places}
          showReset={!isSystem && canAny && !where}
          onWhere={(next) => {
            setPeek(null);
            setWhere(next);
          }}
          onReset={() => set.mutate({ setting: view.system })}
        />
        <YesRows
          scope={scope}
          chat={view.setting.chat}
          may={(row) => access.can(CHANGED_BY[row])}
          seen={(row) => seenOn(view, row, where)}
          onPeek={(row, rung) => setPeek(rung ? { row, rung } : null)}
          onPick={pick}
        />
        {status ? (
          <p role="status" className={cn('border-t border-line px-6 py-3 text-secondary', said?.bad ? 'text-bad' : said ? 'text-muted' : 'text-warn')}>
            {status}
          </p>
        ) : (
          <p role="status" className="sr-only" />
        )}
      </Card>
      <ChatAnswers view={view} canChange={canAny} busy={set.isPending} onChange={setChat} />
      {said?.row === 'chat' ? (
        <InlineError>
          {said.words}
        </InlineError>
      ) : null}
      <p className="text-secondary text-muted">
        <Link to="/$org/settings/say-yes" params={{ org }} className="inline-flex items-center gap-1 hover:text-fg">
          See where you can say yes
          <ArrowRight aria-hidden="true" className="size-4" />
        </Link>
      </p>
    </div>
  );
}

function PageSkeleton() {
  return (
    <div className="grid gap-8" role="status" aria-label="Loading">
      <Skeleton className="h-24 rounded-xl" />
      <div className="grid gap-4">
        <Skeleton className="h-6 w-1/3" />
        {Array.from({ length: 5 }, (_, index) => (
          <Skeleton key={index} className="h-20 rounded-lg" />
        ))}
      </div>
    </div>
  );
}

export function WhatNeedsAYes() {
  const { org } = useParams({ from: '/$org/settings/yes' });
  const query = useConfirmation(org);
  const workspaces = useWorkspaces(org).data ?? [];
  return (
    <>
      <SettingsHeader title="What needs a yes" description="Choose what stops for you, and how you say yes." />
      <QueryView query={query} card skeleton={<PageSkeleton />}>
        {(view) => <Page org={org} view={view} workspaces={workspaces} />}
      </QueryView>
    </>
  );
}
