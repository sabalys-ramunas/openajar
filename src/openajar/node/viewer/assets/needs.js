// openajar live view: what the person has to do now, as one card with one main button.
//
// `needOf` is a plain function of the lane's state, so it can be tested without a browser
// (tests/unit/test_viewer_needs.py). It returns null when nothing is asked of the person. The server
// still decides everything: a button here only starts an action the node checks again.

// needs_human:<what> (openajar.core.pauses words the same holds for the agent)
const CHECKS = {
  captcha: { title: (at) => `Robot check${at}`, still: 'The robot check is still there', task: 'solve it on the screen', now: 'Solve the robot check' },
  checkpoint: { title: (at) => `Security check${at}`, still: 'The security check is still there', task: 'answer it on the screen', now: 'Answer the security check' },
  logged_out: { title: (at) => `Sign-in needed${at}`, still: 'The site still asks to sign in', task: 'sign in on the screen', now: 'Sign in to the site' },
  blocked: { title: (at, site) => `${site || 'The site'} blocked this browser`, still: 'The site still blocks this browser', task: 'follow what the site says on the screen', now: 'Follow what the site says' },
  wrong_account: { title: (at) => `Wrong account${at}`, still: 'The browser is still in the wrong account', task: 'sign in to the right account on the screen', now: 'Sign in to the right account' },
};
const OTHER = { title: (at) => `The agent needs you${at}`, still: 'The page still needs you', task: 'do what the page asks', now: 'Do what the page asks' };

const SIGN_IN = { action: 'sign_in', label: 'Sign in to openajar' };
const TAKE = { action: 'take', label: 'Take over' };

/** "needs_human:captcha on x.com" as { kind: 'needs_human', what: 'captcha', site: 'x.com' }. */
export function holdOf(control) {
  const [head, ...rest] = String(control?.reason || '').trim().split(' on ');
  const [kind, ...what] = head.split(':');
  return { kind: kind.trim(), what: what.join(':').trim(), site: rest.join(' on ').trim() };
}

/** The hold waits for a person, not for a time. */
export const waitsForPerson = (control) => holdOf(control).kind === 'needs_human' && !control?.hold_until;

/**
 * v: { control, laneState, ended, canControl, person, mine, refused, canLogin, clock }
 *   person: this page may act as a person; mine: the person here has control; refused: the last hand back was
 *   refused because the page still shows the check; canLogin: the login form can sign this browser in.
 * Returns { tone, title, text, primary, secondary } or null. With tone "info" nothing is asked.
 */
export function needOf(v) {
  if (v.ended) {
    if (v.ended !== 'expired') return null;
    return v.person
      ? { tone: 'ask', title: 'Open the live view again', text: 'You are signed in, so you do not need a new link.', primary: { action: 'reopen', label: 'Open it again' } }
      : { tone: 'ask', title: 'Is this your browser?', text: 'Sign in to openajar and the live view opens again, with no new link.', primary: SIGN_IN };
  }
  const state = v.control?.state || 'agent';
  if (state === 'agent' || v.laneState === 'quarantined') {
    return v.laneState === 'quarantined' && v.canControl && !v.person
      ? { tone: 'ask', title: 'This browser is locked', text: 'Sign in to openajar to look at it and hand it back.', primary: SIGN_IN }
      : null;
  }
  const hold = holdOf(v.control);
  if (waitsForPerson(v.control)) {
    const check = CHECKS[hold.what] || OTHER;
    const title = v.refused ? check.still : check.title(hold.site ? ` on ${hold.site}` : '', hold.site);
    if (!v.canControl) return { tone: 'ask', title, text: 'The agent waits for a person. This link can only watch.' };
    if (!v.person) {
      return { tone: 'ask', title, text: `Sign in to openajar, then ${check.task}. You come back to this page.`, primary: SIGN_IN };
    }
    if (state === 'human') {
      if (!v.mine || v.control.takeback_requested) return null; // someone else does it, or the agent's own request asks
      return { tone: 'ask', title: check.now, text: 'When the page is past it, hand back and the agent goes on.', primary: { action: 'hand_back', label: 'Done, hand back' } };
    }
    if (v.refused) {
      return { tone: 'ask', title, text: 'The agent stays off until the page is past it. Take over to finish it, or to open another page.', primary: TAKE };
    }
    if (hold.what === 'logged_out' && v.canLogin) {
      return { tone: 'ask', title, text: 'Type your login into a form here, or take over and sign in on the screen.', primary: { action: 'login', label: 'Log in' }, secondary: TAKE };
    }
    return { tone: 'ask', title, text: `Take over, ${check.task}, then hand back.`, primary: TAKE, secondary: { action: 'hand_back', label: 'Hand back' } };
  }
  if (v.canControl && !v.person) {
    return state === 'human'
      ? { tone: 'ask', title: 'Sign in to use the screen', text: 'Agents are off the screen. An agent may hold this link too, so only you, signed in, can click and type.', primary: SIGN_IN }
      : { tone: 'ask', title: 'The agent is stopped', text: 'Sign in to openajar to take over, or to let the agent go on.', primary: SIGN_IN };
  }
  if (state === 'paused' && v.control.hold_until) {
    const at = v.clock?.(v.control.hold_until);
    return { tone: 'info', title: `${hold.site || 'The site'} asked for a slower pace`, text: `Nothing to do. The agent goes on by itself${at ? ` at ${at}` : ' after a rest'}.` };
  }
  return null;
}
