/**
 * One approval as a person reads it, decision first: whose account, the plain question, one line of
 * why it stopped, the thing itself as it will look, a quiet row of facts (who asked, who sees it,
 * can it be undone, until when, how big it is), and two buttons named for the action. Everything
 * technical sits behind "Technical details".
 *
 * Used by Needs you (desk and phone), the one-by-one view and a Review link, so the same item
 * reads the same everywhere.
 */
import { Link } from '@tanstack/react-router';
import { AlertTriangle, Check, ChevronRight, Clock, Fingerprint, Hand, Lock, RotateCcw, ShieldAlert, Users, X } from 'lucide-react';
import type { ReactNode } from 'react';
import { useAccess } from '@/api/hooks';
import type { Approval } from '@/api/types';
import { AgentMark, BusinessMark } from '@/components/brand/identity';
import { SiteMark } from '@/components/brand/site-mark';
import { Button } from '@/components/ui/button';
import { CopyButton, Detail, Kbd } from '@/components/ui/misc';
import { cn } from '@/lib/cn';
import { dateTime } from '@/lib/format';
import { usePrincipalName } from '@/lib/use-principal';
import { EFFECT_WORDS } from '@/lib/vocabulary';
import { TapLine, YesStep } from '@/features/confirmations/yes-step';
import { ChangedNotice, RefusedDelivery } from './approval-detail';
import { PostPreview } from './post-preview';
import type { Blocker, Fact, Verbs, Where } from './words';
import { SCALE, blockerOf, factsOf, questionOf, scaleOf, verbsOf, whereOf, whyAsked } from './words';

/** "How big is this?": four short steps in amber, filled up to this one, then its name. Small enough for the facts row. */
export function ScaleChip({ step }: { step: number }) {
  return (
    <span role="img" aria-label={`How big is this: ${SCALE[step]}`} className="inline-flex items-center gap-2" title={`How big is this? ${SCALE[step]}`}>
      <span className="grid w-12 shrink-0 grid-cols-4 gap-px" aria-hidden="true">
        {SCALE.map((label, index) => (
          <span key={label} className={cn('h-1 rounded-full', index <= step ? 'bg-warn-dot' : 'bg-pressed')} />
        ))}
      </span>
      <span aria-hidden="true">{SCALE[step]}</span>
    </span>
  );
}

const FACT_ICON = { audience: Users, undo: RotateCcw, deadline: Clock } as const;

/** Where to change why this one asked: its routine, or else its account. */
function ChangeLink({ org, approval }: { org: string; approval: Approval }) {
  const flow = approval.flow_target?.replace(/^flow:/, '').replace(/@.*$/, '');
  const [ws, name] = approval.lane.split('/');
  if (flow) {
    return (
      <Link to="/$org/flows/$flow" params={{ org, flow }} className="link">
        Change this
      </Link>
    );
  }
  if (!ws || !name) return null;
  return (
    <Link to="/$org/lanes/$ws/$name" params={{ org, ws, name }} className="link">
      Change this
    </Link>
  );
}

/**
 * The facts in one quiet row: who asked and when, who will see it, can it be undone, until when, and how
 * big it is. Each says its second line on hover; the reason it asked has a line of its own (`WhyLine`).
 */
export function Facts({ facts, approval }: { facts: Fact[]; approval: Approval }) {
  return (
    <ul aria-label="About this" className="flex flex-wrap items-center gap-x-5 gap-y-2 text-secondary text-muted">
      {facts
        .filter((fact) => fact.key !== 'why')
        .map((fact) => {
          const Icon = fact.key === 'asked' || fact.key === 'why' ? null : FACT_ICON[fact.key];
          return (
            <li key={fact.key} className="flex min-w-0 items-center gap-2" title={fact.detail ?? undefined}>
              {Icon ? <Icon aria-hidden="true" className="size-4 shrink-0 text-faint" /> : <AgentMark principal={approval.requested_by} size={16} />}
              <span className="break-words">{fact.title}</span>
            </li>
          );
        })}
      <li className="flex items-center">
        <ScaleChip step={scaleOf(approval.effect)} />
      </li>
    </ul>
  );
}

const WHY_ICON = { safety: ShieldAlert, chosen: Hand, always: Lock } as const;

/**
 * Why it stopped, in one line with the place to change it: a safety check (after the agent read words
 * from outside) leads to What needs a yes, a switch someone turned on leads to its routine or account,
 * and money or what can't be undone says it always asks.
 */
export function WhyLine({ org, approval }: { org: string; approval: Approval }) {
  const why = whyAsked(approval);
  if (!why) return null;
  const Icon = WHY_ICON[why.kind];
  const safety = why.kind === 'safety';
  return (
    <div role={safety ? 'note' : undefined} className={cn('flex items-start gap-3 rounded-lg border px-3 py-2', safety ? 'border-(--wait-line) bg-(--wait-soft)' : 'border-line')}>
      <Icon aria-hidden="true" className={cn('translate-y-0.5 size-4 shrink-0', safety ? 'text-warn' : 'text-faint')} />
      <p className="min-w-0 flex-1 text-secondary text-pretty break-words text-muted">
        <span className="font-medium text-fg">{why.title}</span>.{why.detail ? <> {why.detail}</> : null}
        {safety ? (
          <>
            {' '}
            <Link to="/$org/settings/yes" params={{ org }} className="link whitespace-nowrap">
              Change what needs a yes
            </Link>
          </>
        ) : why.kind === 'chosen' ? (
          <>
            {' '}
            <ChangeLink org={org} approval={approval} />
          </>
        ) : null}
      </p>
    </div>
  );
}

/** Before deciding: this account cannot act, so a yes waits. With the fix, never after the fact. */
export function BlockerNotice({ org, approval, blocker }: { org: string; approval: Approval; blocker: Blocker }) {
  const [ws = '', name = ''] = approval.lane.split('/');
  return (
    <div role="note" className="flex items-start gap-3 rounded-lg border border-(--wait-line) bg-(--wait-soft) px-3 py-2">
      <AlertTriangle aria-hidden="true" className="translate-y-0.5 size-4 shrink-0 text-warn" />
      <p className="min-w-0 flex-1 text-secondary break-words text-fg">{blocker.sentence}</p>
      {ws && name ? (
        <Button asChild size="sm" className="shrink-0">
          <Link to="/$org/lanes/$ws/$name" params={{ org, ws, name }}>
            {blocker.fix}
          </Link>
        </Button>
      ) : null}
    </div>
  );
}

interface ButtonsProps {
  verbs: Verbs;
  onYes: () => void;
  onNo: () => void;
  /** Off for a moment after the item arrives, so a tap meant for the one before cannot land. */
  armed: boolean;
  who: string;
  /** Show the A and D keys: on a desk only. */
  keys?: boolean;
  /** A tap isn't enough here, so the yes carries the fingerprint and nothing else does. */
  proof?: boolean;
}

/** No on the left, yes on the right, named for the action: full width on a phone, at the right on a desk. */
export function DecisionButtons({ verbs, onYes, onNo, armed, who, keys: wantKeys = true, proof }: ButtonsProps) {
  // A long label ("Post it once fixed") needs the room more than the key hint does.
  const keys = wantKeys && verbs.yes.length <= 10 && verbs.no.length <= 10;
  // What no means is said on the button itself, on hover and to a screen reader, not in a line under it.
  const noMeans = `${verbs.no} tells ${who} no. ${verbs.noMeans}`;
  return (
    <div className="grid gap-2">
      <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap sm:justify-end" data-armed={armed || undefined}>
        <Button size="lg" className="h-auto min-h-10 px-4 whitespace-normal" icon={<X className="size-4" />} disabled={!armed} onClick={onNo} title={noMeans}>
          {verbs.no}
          {keys ? (
            <Kbd aria-hidden="true" className="ml-1 hidden lg:inline-flex">
              D
            </Kbd>
          ) : null}
        </Button>
        <Button variant="primary" size="lg" className="h-auto min-h-10 px-4 whitespace-normal" icon={proof ? <Fingerprint className="size-4" /> : <Check className="size-4" />} disabled={!armed} onClick={onYes}>
          {verbs.yes}
          {keys ? (
            <Kbd aria-hidden="true" className="ml-1 hidden border-on-primary/30 bg-transparent text-on-primary/70 lg:inline-flex">
              A
            </Kbd>
          ) : null}
        </Button>
      </div>
    </div>
  );
}

/** Where the decided card was: done, with no button where the finger just was. */
export function DoneState({ approval, decision, label }: { approval: Approval; decision: 'approve' | 'deny'; label: string }) {
  const yes = decision === 'approve';
  return (
    <div role="status" className="flex min-h-10 animate-fade-in items-center justify-center gap-2 rounded-md border border-line bg-inset px-4 py-2 text-label sm:justify-end" data-done={approval.id}>
      {yes ? <Check aria-hidden="true" className="size-4 text-ok" /> : <X aria-hidden="true" className="size-4 text-muted" />}
      {label}
    </div>
  );
}

/** The check drawn over the preview once it is decided. */
function DoneMark({ decision }: { decision: 'approve' | 'deny' }) {
  return (
    <div aria-hidden="true" className="absolute inset-0 flex animate-fade-in items-center justify-center">
      <span className={cn('flex size-20 animate-pop-in items-center justify-center rounded-full bg-card shadow-popover', decision === 'approve' ? 'text-ok' : 'text-muted')}>
        {decision === 'approve' ? <Check className="size-10" strokeWidth={2.5} /> : <X className="size-10" strokeWidth={2.5} />}
      </span>
    </div>
  );
}

interface TechnicalProps {
  org: string;
  approval: Approval;
  open: boolean;
  onToggle: () => void;
  /** "Always allow posts like this", for those who may set it up. */
  allowAgain?: ReactNode;
}

/** Ids, the effect, the routine, the content ID: for whoever wants them, closed by default. */
export function TechnicalDetails({ org, approval, open, onToggle, allowAgain }: TechnicalProps) {
  const nameOf = usePrincipalName(org);
  const what = approval.flow_target ?? approval.tool;
  return (
    <div>
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="-ml-1 inline-flex h-8 items-center gap-1 rounded-sm px-1 text-secondary text-faint hover:text-fg"
      >
        <ChevronRight aria-hidden="true" className={cn('size-4 transition-transform duration-(--duration-base) ease-standard', open && 'rotate-90')} />
        Technical details
      </button>
      {open ? (
        <div className="mt-2 grid gap-2">
          <dl className="divide-y divide-line rounded-lg border border-line px-3">
            <Detail label="The computer says">{approval.summary}</Detail>
            {approval.reason ? <Detail label="Why it asks">{approval.reason}</Detail> : null}
            <Detail label="Effect">
              <span className="mono">{approval.effect}</span> · {EFFECT_WORDS[approval.effect].word}
            </Detail>
            {what ? (
              <Detail label={approval.flow_target ? 'Routine' : 'Tool'}>
                <span className="mono break-all">{what}</span>
              </Detail>
            ) : null}
            {approval.lane ? (
              <Detail label="Account">
                <span className="mono">{approval.lane}</span>
              </Detail>
            ) : null}
            <Detail label="Asked by">
              {nameOf(approval.requested_by)} <span className="mono text-faint">{approval.requested_by.id}</span>
              {approval.requested_by.thread ? <span className="mono block text-faint">{approval.requested_by.thread}</span> : null}
            </Detail>
            <Detail label="Asked at">{dateTime(approval.created_at)}</Detail>
            <Detail label="Ends at">{dateTime(approval.expires_at)}</Detail>
          </dl>
          <div>
            <p className="text-secondary text-faint">Content ID. A yes covers exactly this; if anything changes, you are asked again.</p>
            <div className="mt-1 flex items-start gap-2 rounded-md bg-inset py-1 pr-1 pl-2">
              <code className="mono min-w-0 flex-1 py-1 text-caption break-all text-muted">{approval.content_hash}</code>
              <CopyButton text={approval.content_hash} label="Copy content ID" />
            </div>
          </div>
          {allowAgain}
        </div>
      ) : null}
    </div>
  );
}

export interface Shown {
  where: Where;
  question: string;
  verbs: Verbs;
  facts: Fact[];
  blocker: Blocker | null;
  who: string;
}

/** Everything the card says, worked out once. */
export function useShown(org: string, approval: Approval, businessName: string | null): Shown {
  const nameOf = usePrincipalName(org);
  // In a sentence: "Let you look at this?", "Don't post tells you no." (never "tells You no").
  const who = nameOf(approval.requested_by, { inSentence: true });
  const where = whereOf(approval, businessName);
  const blocker = blockerOf(approval, where);
  return {
    where,
    question: questionOf(approval, where, who),
    verbs: verbsOf(approval, where, blocker?.state ?? null),
    facts: factsOf(approval, where, who),
    blocker,
    who,
  };
}

interface CardProps {
  org: string;
  approval: Approval;
  shown: Shown;
  color: string | null;
  /** The buttons, or the done state in their place. */
  actions: ReactNode;
  /** Decided here a moment ago: the check over the preview. */
  done?: 'approve' | 'deny' | null;
  changed?: boolean;
  technical: ReactNode;
  /** On a phone the buttons ride along at the bottom, in reach of a thumb. */
  stickyActions?: boolean;
  /** On a desk inside a card: the answers sit in a band across the card's foot (the parent's padding is 24 px). */
  band?: boolean;
  /** The ask's state at the head's right: "Waiting for you", "Costs money". */
  status?: ReactNode;
}

/** Whose account: the business, then the site and the handle it acts as. */
function Head({ where, color, question, status }: { where: Where; color: string | null; question: string; status?: ReactNode }) {
  return (
    <header className="grid gap-3">
      <div className="flex min-w-0 items-center gap-3">
        <BusinessMark name={where.business ?? 'Business'} color={color} size={32} />
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 text-secondary text-muted">
          <span className="truncate font-medium text-fg">{where.business ?? 'No business'}</span>
          {where.siteLabel ? (
            <span className="flex min-w-0 items-center gap-1">
              {where.site ? <SiteMark site={where.site} size={14} label={false} /> : null}
              <span className="truncate">{where.handle ?? where.siteLabel}</span>
            </span>
          ) : null}
        </span>
        {status ? <span className="shrink-0">{status}</span> : null}
      </div>
      <h2 className="text-page-title-compact break-words">{question}</h2>
    </header>
  );
}

export function DecisionCard({ org, approval, shown, color, actions, done, changed, technical, stickyActions, band, status }: CardProps) {
  const { where } = shown;
  // "Just a tap" tells a person how to answer. Someone who cannot answer it is not told how.
  const canAnswer = useAccess(org).can('approvals.decide');
  const tap = canAnswer ? <TapLine approval={approval} /> : null;
  const notices = (
    <>
      {changed ? <ChangedNotice /> : null}
      <RefusedDelivery approval={approval} />
      <WhyLine org={org} approval={approval} />
      {shown.blocker ? <BlockerNotice org={org} approval={approval} blocker={shown.blocker} /> : null}
    </>
  );
  // The thing itself, full width, with what it is said in one quiet line over it.
  const preview = (
    <section aria-label="If you say yes" className="grid min-w-0">
      <PostPreview approval={approval} where={where} color={color} bare>
        {done ? <DoneMark decision={done} /> : null}
      </PostPreview>
    </section>
  );
  const about = (
    <div className="grid gap-2 border-t border-line pt-4">
      <Facts facts={shown.facts} approval={approval} />
      {technical}
    </div>
  );

  if (band) {
    // The desk: the decision, the thing, the facts, then the answers in a band pinned to the card's foot.
    return (
      <article aria-label={shown.question} className="grid gap-5">
        <Head where={where} color={color} question={shown.question} status={status} />
        {notices}
        {preview}
        <YesStep approval={approval} />
        {about}
        <div className="sticky bottom-0 z-10 -mx-6 -mb-6 flex flex-wrap items-center gap-x-6 gap-y-3 rounded-b-xl border-t border-line bg-inset px-6 py-3">
          <div className="min-w-0 flex-1 basis-56 [&_p]:justify-start">{tap}</div>
          <div className="min-w-0 basis-auto">{actions}</div>
        </div>
      </article>
    );
  }

  const actionsBox = stickyActions ? (
    <div className="sticky bottom-[calc(var(--tabbar-height)+env(safe-area-inset-bottom))] z-10 -mx-4 grid gap-2 border-t border-line bg-card/95 px-4 pt-3 pb-3 backdrop-blur md:bottom-0 lg:static lg:mx-0 lg:bg-transparent lg:px-0 lg:pb-0 lg:backdrop-blur-none">
      {actions}
      {tap}
    </div>
  ) : (
    <div className="grid gap-2 border-t border-line pt-4">
      {actions}
      {tap}
    </div>
  );
  return (
    <article aria-label={shown.question} className="grid gap-5">
      <Head where={where} color={color} question={shown.question} status={status} />
      {notices}
      {preview}
      <YesStep approval={approval} />
      {actionsBox}
      {about}
    </article>
  );
}
