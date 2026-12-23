// Installed as a local Claude Code Mod. No conversation text is read from disk.
// COMMAND is an absolute argv, never a shell command. The only file read is an
// opaque, short-lived action ID. Python checks the actual process and database.
const COMMAND = __RTR_COMMAND__
const INBOX = __RTR_INBOX__
function clientRoot(path) {
  // Match watch_core.client_root without folding case-sensitive directories.
  if (__RTR_WINDOWS__ && typeof path === 'string' && /^[a-zA-Z]:[\\/]/.test(path)) {
    return path[0].toUpperCase() + path.slice(1).replace(/\//g, '\\')
  }
  return path
}

let generation = 0
let polling = false
let timer
let current
let lastId = ''

async function call($, method, session, id) {
  const answer = await $.process.run([...COMMAND, method, session, id], { timeoutMs: 12000 })
  if (answer.exitCode !== 0) return null
  return JSON.parse(answer.stdout)
}

async function report($, task, outcome) {
  try { await call($, outcome, task.session, task.id) } catch {
    // A lost response must never create another submission.
  }
}

async function poll($) {
  if (polling) return
  if (current) {
    const task = current
    if (task.turn && await $.fs.exists(INBOX + 'stop-' + task.id) && current === task) {
      await $.turn.abort({ turnId: task.turn })
    }
    return
  }
  polling = true
  const snapshot = generation
  let task
  try {
    const session = await $.session.id()
    if (!/^[0-9a-f-]{36}$/.test(session)) return
    const file = INBOX + session
    if (!await $.fs.exists(file)) return
    const id = (await $.fs.read(file)).trim()
    if (!/^[0-9a-f]{32}$/.test(id) || id === lastId) return
    lastId = id
    const info = await $.session.info()
    if (info.state?.status !== 'idle' || info.state.waitingFor || snapshot !== generation) {
      await call($, 'decline', session, id)
      return
    }
    const grant = await call($, 'take', session, id)
    if (!grant?.text) return
    task = { session, id, limit: grant.limit, marker: grant.marker, asked: new Set() }
    const same = session === await $.session.id() && clientRoot(grant.root) === clientRoot(await $.session.root())
    const now = await $.clock.now()
    const check = await $.session.info()
    if (!same || now > grant.until || check.state?.status !== 'idle' || check.state.waitingFor || snapshot !== generation) {
      await report($, task, 'cancelled')
      return
    }
    current = task
    const result = await $.prompt.submit({ text: grant.text })
    if (result.drop !== undefined && current === task) {
      current = undefined
      await report($, task, 'refused')
    }
  } catch {
    if (task && current === task && !task.turn) {
      current = undefined
      await report($, task, 'unknown')
    }
  } finally {
    polling = false
  }
}

export function register(on) {
  on('session.start', ($, e, next) => {
    generation++
    if (timer) timer.cancel()
    timer = $.clock.every(3000, async () => { await poll($) })
    return next(e)
  })
  on('session.end', ($, e, next) => {
    generation++
    if (timer) timer.cancel()
    return next(e)
  })
  on('prompt.submit', ($, e, next) => {
    generation++
    return next(e)
  })
  on('classic.Notification', ($, e, next) => {
    if (e.notification_type?.startsWith('quota_auto_resume_')) generation++
    return next(e)
  })
  on('classic.Interrupt', ($, e, next) => {
    generation++
    return next(e)
  })
  // That event only reports the classifier of auto mode. For everything else the engine's verdict counts: `deny` is final, and an
  // `ask` was refused if the call never ran, whether by the person, by the mode or because nobody could be asked.
  on('classic.PermissionDenied', ($, e, next) => {
    if (current?.turn) current.denied = true
    return next(e)
  })
  on('tool.check', async ($, e, next) => {
    const verdict = await next(e)
    if (current?.turn && e.tool_use_id) {
      if (verdict.decision === 'deny') current.denied = true
      else if (verdict.decision === 'ask') current.asked.add(e.tool_use_id)
      else current.asked.delete(e.tool_use_id)
    }
    return verdict
  }).catch(($, e, next) => next(e))
  on('classic.PostToolUse', ($, e, next) => {
    current?.asked.delete(e.tool_use_id)
    return next(e)
  })
  on('classic.PostToolUseFailure', ($, e, next) => {
    current?.asked.delete(e.tool_use_id)
    return next(e)
  })
  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      generation++
      const task = current
      if (task && !task.turn) {
        if (e.text.includes(task.marker)) {
          task.turn = e.turnId
          await report($, task, 'started')
        } else {
          current = undefined
          await report($, task, 'unknown')
        }
      }
    }
    return next(e)
  })
  on('turn.step', async function* ($, e, next) {
    if (current?.turn === e.turnId && e.agentId === undefined && e.index >= current.limit) {
      current.capped = true
      await $.turn.abort({ turnId: e.turnId })
    }
    return yield* next(e)
  })
  on('turn.complete', async ($, e, next) => {
    if (current?.turn === e.turnId && e.agentId === undefined) {
      const task = current
      current = undefined
      const denied = task.denied || !e.isAborted && task.asked.size > 0
      await report($, task, task.capped ? 'capped' : denied ? 'denied' : e.isAborted ? 'cancelled' : 'ended')
    }
    return next(e)
  })
}
