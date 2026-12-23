'use strict';
// Every sentence for codes that come from the command line part. Shared by the extension host (require) and the webview (script tag).
(root => {
  const two = n => String(n).padStart(2, '0');
  const nowS = () => Date.now() / 1000;

  function clock(ts, now = nowS()) {
    if (!ts) return '';
    const d = new Date(ts * 1000), n = new Date(now * 1000);
    const hm = two(d.getHours()) + ':' + two(d.getMinutes());
    const day = Math.round((new Date(d.getFullYear(), d.getMonth(), d.getDate()) - new Date(n.getFullYear(), n.getMonth(), n.getDate())) / 864e5);
    if (day === 0) return hm;
    if (day === 1) return '明天 ' + hm;
    if (day === -1) return '昨天 ' + hm;
    if (day > 1 && day < 7) return '周' + '日一二三四五六'[d.getDay()] + ' ' + hm;
    return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${hm}`;
  }

  function span(seconds) {
    if (seconds < 5400) return Math.max(1, Math.round(seconds / 60)) + ' 分钟';
    if (seconds < 129600) return Math.round(seconds / 3600) + ' 小时';
    return Math.round(seconds / 86400) + ' 天';
  }

  function windowName(kind) {
    if (kind === 'five_hour') return '5 小时额度';
    if (kind === 'seven_day') return '本周额度';
    if (typeof kind === 'string' && /^(model:|seven_day_)/.test(kind)) {
      const name = kind.replace(/^(model:|seven_day_)/, '');
      return name[0].toUpperCase() + name.slice(1) + ' 模型额度';
    }
    return '额度';
  }

  const MODE = {observe: '仅提醒', managed: '自动续跑'};
  const PERMISSION = {readonly: '只读', edit: '允许编辑文件', project: '沿用项目权限'};
  const REVIEW = {cli: 'Codex 自动审阅', gui: '在 Codex 应用里审阅', 'gui-queue': '发到指定的 Codex 会话', dot: '只准备审阅包'};
  const VERDICT = {complete: '通过', rework: '需要修改', wait: '需人工确认'};
  const PRESENCE = {busy: '运行中', idle: '空闲', closed: '已关闭', unknown: '状态未知'};
  const NEEDS = {'permission prompt': '批准权限', 'permission review': '核对续跑时被拒绝的操作', 'input needed': '回答问题', 'sandbox request': '处理沙箱请求', 'worker request': '处理子任务请求', 'dialog open': '处理对话框'};
  const HOOKS = {ok: '已就绪', none: '未安装', old: '需要更新', other: '指向另一个状态库', disabled: '已在项目设置中禁用', broken: '无法读取设置文件', gone: '文件夹不存在'};

  // ------------------------------------------------ refusals and errors

  const PROBLEM = {
    'mod-unknown': '未收到原进程的完整回执，暂不补发。',
    'suspected-checkpoint': '疑似因额度提前收尾，仍有工作未完成。',
    'bad-time': '时间需要带时区，而且要在将来。', 'bad-session': '会话 ID 应为小写的完整 UUID。', 'path-form': d => `文件要用项目内的相对路径：${d.file || ''}`,
    'path-sensitive': d => `这个路径像是敏感文件，不会读取：${d.file || ''}`, 'file-kind': d => `不是普通文件，或者经过了链接：${d.file || ''}`,
    'file-missing': d => `文件还不存在：${d.file || ''}`, 'file-unreadable': d => `无法读取文件：${d.file || ''}`, 'file-large': d => `文件超过 1 MB：${d.file || ''}`,
    'file-text': d => `文件不是 UTF-8 文本：${d.file || ''}`, 'bundle-large': '审阅材料合计超过 5 MB。', criterion: d => `验收项「${d.check || ''}」没有满足：${d.file || ''}`,
    'bad-goal': d => ({id: '目标 ID 只能用字母、数字、- 和 _，最长 64 位。', goal: '目标说明需要 1 到 8000 个字。', title: '标题最长 120 个字。', criteria: '需要 1 到 25 条验收项。', review_files: '附加文件最多 40 个。'})[d.field]
      || (d.field ? `验收项「${d.field}」没有填完整。` : '目标缺少必填内容。'),
    'goal-file': '目标文件不存在、过大或不是 JSON。', 'goal-exists': d => `已经有同名目标：${d.goal || ''}`, 'no-goal': '没有找到这个目标。', 'which-goal': '这个会话有多个目标，请指定一个。',
    'too-many': '一个会话最多同时跟踪 20 个目标。',
    'bad-rule': d => ({idle: '静默时间应为 1 分钟到 24 小时。', hours: '有效期应为 1 小时到 14 天。', gui_thread: '需要填写只读审阅会话的 ID。', review: '审阅方式无效。'})[d.field] || '规则填写有误。',
    'bad-option': d => ({model: '模型名称无效。', max_turns: '轮数应为 1 到 200。', name: '名称最长 80 个字。'})[d.field] || '选项无效。',
    'bad-limit': '数值超出允许范围。', 'bad-job': '作业名称无效，或者状态不对。', 'bad-request': '扩展与命令行版本不兼容，请更新。',
    'newer-state': '状态库由更新的版本写入，请更新扩展。', database: '暂时无法打开状态库，请稍后再试。', internal: '内部错误，请到「设置与诊断」查看。', gateway: (d, text) => gatewayText(text),
    'permission-denied': '有操作未获权限，需人工核对。', untracked: '这个会话没有登记。', 'no-folder': '项目文件夹不存在。', 'project-busy': '请先删除这个项目下保留的会话记录。', 'other-project': '会话的工作目录与所选项目或已有记录不符，请刷新列表后核对。', moved: '这个会话已在副本中继续，请管理副本。',
    disabled: '已停止跟踪。', finished: '这个目标已经通过审阅。', deadline: '有效期已过，请先延长。', external: '请先确认没有外部作业，或者都已登记。', owner: '该会话正由其他续跑进程使用。',
    'no-incident': '当前没有待恢复的额度中断记录。', marker: '暂无可送审的完成结果。', busy: '会话正在运行，请在空闲后重试。', changed: '验收文件已变更，请让 Claude 重新提供完成行。', claimed: '另一个窗口已经在处理。',
    'not-running': '当前步骤已结束。', 'not-managed': '此会话未启用自动续跑。', open: '该会话已在其他客户端中打开。', quota: '额度尚未恢复。',
    'no-claude': '找不到 Claude Code 命令行程序 claude。', 'no-codex': '找不到 Codex 命令行程序 codex。', login: d => (d.client === 'codex' ? 'Codex' : 'Claude Code') + ' 尚未登录。', 'run-login': '后台运行的 Claude Code 未检测到有效登录，请在终端运行 claude 检查登录状态。', paid: '套餐额度已用尽，为避免使用付费额度，已暂停至下次重置',
    'hooks-required': '请先安装或更新项目 Hook。', 'client-closed': '原客户端已关闭，请核对会话进度。', conflict: '检测到其他客户端接管，请核对进度。',
    'old-claude': 'Claude Code 版本过旧，需要 2.1.335 或更新。请先在终端运行 claude update。',
    'folder-moved': '会话的工作目录已移走，或者现在指向别处。请核对后在实际目录里打开会话。',
    'client-timeout': '官方程序没有及时响应。', 'client-start': '官方程序启动失败。', 'client-failed': 'Claude Code 异常退出。', 'no-list': 'Claude Code 没有返回会话列表。',
    'usage-failed': '无法读取额度。', 'usage-model-call': '当前版本的 Claude Code 查询额度时会调用模型，已暂停自动查询。', 'usage-format': '无法识别当前额度报告的格式。', 'too-soon': '查询间隔过短，请在 30 秒后重试。',
    credential: d => `审阅材料中可能含有密钥：${d.file || ''}`, isolation: '无法将 Codex 的读取范围限制在审阅包内，未送审。请改用「在 Codex 应用里审阅」或「只准备审阅包」。', verdict: 'Codex 没有给出可用的结论。', 'codex-queue': 'Codex 没有接收排队消息。',
    'codex-limit': 'Codex 额度已用尽。', 'codex-failed': 'Codex 没有完成审阅。',
    'judge-missing': '已开启预检，请先配置网关。', 'judge-failed': '预检网关没有返回结果。', 'judge-veto': '预检认为回复没有明确说全部完成。',
    'settings-link': '项目的 .claude 或设置文件是链接，没有写入。', 'settings-file': '项目设置文件不是普通文件，或者过大。', 'settings-json': '项目设置文件里有注释或格式错误，没有写入。', 'hooks-disabled': '项目设置关闭了 Hook（disableAllHooks）。',
    'settings-changed': '项目设置已变更，请重新预览。', 'no-review': '审阅记录不存在。',
    limited: '再次达到额度上限。', 'max-turns': '达到了轮数上限。', time: '超过了时间上限。', stopped: '已按要求停止。', 'no-turn': 'Claude Code 未开始执行，请检查其他 Hook 是否拦截了请求。', interrupted: '运行被中断。', 'process-gone': '进程已退出，可能由系统重启或强制退出引起。', 'run-failed': '上次自动续跑异常结束，完成声明无效。',
  };
  function problem(code, detail = {}, text = '') {
    const say = PROBLEM[code];
    return typeof say === 'function' ? say(detail, text) : say || text || '出现未知问题。';
  }

  function gatewayText(text = '') {
    const http = /HTTP (\d{3})/.exec(text);
    if (http) return `网关返回 HTTP ${http[1]}。请核对地址、模型和密钥。`;
    if (/connection or TLS/.test(text)) return '无法连接网关，请检查地址和网络。';
    if (/truncated/.test(text)) return '回复被输出上限截断，请调高输出上限。';
    if (/HTML/.test(text)) return '网关返回了网页，请核对 API 地址。';
    if (/Chat Completions JSON|Messages JSON/.test(text)) return '网关使用的协议与当前配置不符，请切换请求协议。';
    if (/credential|Missing/.test(text)) return '缺少网关密钥，或者密钥格式无效。';
    if (/HTTPS/.test(text)) return '请填写不含参数的 HTTPS 地址。';
    return '网关的回复不符合约定，请核对协议和模型。';
  }

  // ------------------------------------------------ why a goal or session waits

  const NOTE = {
    'marker-none': '最近一次回复未声明完成', 'marker-other': '最近一次回复仅完成了其他目标', 'marker-broken': '完成行格式有误', 'no-reply': '最近一次没有文字回复',
    'reply-large': '完成时的回复太长', 'background-unknown': '无法获取后台任务状态', scheduled: '声明完成时仍有定时唤醒任务', background: '声明完成时仍有后台任务在运行', decision: '回复中有待确认事项或已移交任务，暂不送审',
    'marker-checks': n => '完成行中的验收项不匹配' + (n.missing?.length ? '，缺少 ' + n.missing.join('、') : '') + (n.extra?.length ? '，多出 ' + n.extra.join('、') : ''),
  };
  const QUIET_NOTES = ['marker-none', 'marker-other', 'no-reply'];
  function noteText(n) {
    if (!n) return '进行中，等待 Claude 完成';
    const say = NOTE[n.code];
    if (say) return typeof say === 'function' ? say(n) : say;
    if (n.code === 'run-failed') return problem(n.code);
    return '已宣布完成，但' + problem(n.code, n).replace(/。$/, '');
  }

  // Registered for a session that has not begun: created here, never seen by a hook, not running.
  const running = x => x.runs.find(r => r.action === 'resume' && ['claimed', 'dispatching'].includes(r.status));
  const stateText = x => !x.enabled ? '已停止跟踪' : running(x) ? '自动续跑中' : unstarted(x) ? '新会话' : PRESENCE[x.presence];
  const unstarted = x => x.phase === 'enrolled' && !x.heard && !['busy', 'idle'].includes(x.presence);
  function openText(g, x) {
    if (g.note && !QUIET_NOTES.includes(g.note.code)) return noteText(g.note);
    if (unstarted(x)) return '会话尚未启动';
    if (x.needs) return `请${NEEDS[x.needs] || '处理'}`;
    if (x.presence === 'busy') return '进行中';
    if (!x.heard) return '已登记，将在会话下次活动时发送目标说明';
    if (!g.note && x.presence !== 'closed') return '进行中，等待 Claude 完成';
    return ({idle: '会话空闲，', closed: '会话已关闭，'}[x.presence] || '') + ({'marker-other': '最近一次回复仅完成了其他目标', 'no-reply': '最近一次没有文字回复'}[g.note?.code] || '尚未声明完成');
  }

  function goalText(g, x, now = nowS()) {
    const code = g.gate.code, until = clock(g.gate.until, now), last = g.reviewed;
    if (g.finished) return `${last?.verdict === 'complete' ? '已通过审阅' : '由你确认完成'} · ${clock(g.finished, now)}`;
    if (!g.enabled || !x.enabled) return '已停止跟踪';
    if (x.runs.some(r => r.goal === g.id && r.action === 'review' && ['claimed', 'dispatching'].includes(r.status))) return '正在审阅';
    if (code === 'quota' && x.incident?.attempted) return '已检测到活动，暂不重复启动';
    if (code === 'quota' && x.incident?.needs_input) return '待确认事项或后台任务，暂不续跑';
    if (code === 'quota' && x.incident?.cause === 'suspected') return '阶段总结中还有未完成工作，待核对';
    if (code === 'quota' && x.incident?.native === 'quota_auto_resume_stale') return '请在原会话按回车确认';
    if (!g.monitor && code === 'quota') return '监控已暂停，不会自动继续';
    if (!g.monitor && ['ready', 'close', 'quiet', 'idle-unknown', 'again', 'budget', 'running', 'cooldown'].includes(code)) return '已完成，监控已暂停，不会送审';
    switch (code) {
      case 'tracking':
        if (x.resume_problem) return '上次续跑已中断，' + problem(x.resume_problem);
        if (!g.monitor) return '监控已暂停';
        if (x.needs) return '等待处理，暂不续跑';
        if (x.mode === 'observe') return '正在监控额度，恢复后仅提醒';
        if (!x.external) return '请确认外部作业登记情况以启用自动续跑';
        if (x.presence === 'busy') return '会话正在运行，不会重复启动';
        return '正在监控额度，尚未检测到额度中断';
      case 'ready': return '已完成，即将送审';
      case 'marker': return openText(g, x);
      case 'quota': return x.resume.code === 'native' ? '已检测到继续，不会重复启动' : x.mode === 'observe' ? '额度恢复后仅提醒' : '等待额度和会话状态确认';
      case 'suspended': return g.note?.code === 'changed' ? '文件已变化，需要新的完成行' : '完成结果待核对，等新的完成行或由你确认';
      case 'close': return '已完成，待会话关闭后送审';
      case 'quiet': return `已完成，若无新活动，将于 ${until} 送审`;
      case 'busy': return '等待会话进入空闲状态';
      case 'idle-unknown': return '已完成，正在确认会话已经空闲';
      case 'result': return g.candidate ? '已完成，等待本次续跑正常结束' : '自动续跑中';
      case 'again': return `审阅暂时失败，${until} 再试`;
      case 'same': return last?.verdict ? `审阅结论：${VERDICT[last.verdict]}，之后内容没有变化` : last?.status === 'handoff_ready' ? '审阅包已就绪' : '已送审，内容没有变化';
      case 'attempts': return '已达到审阅次数上限';
      case 'claimed': return last?.status === 'reviewed' ? `审阅结论：${VERDICT[last.verdict]}` : '上次审阅没有完成';
      case 'budget': return `已达到每日自动审阅次数上限，${until} 后继续`;
      case 'running': return '等待其他审阅结束';
      case 'cooldown': return `Codex 额度已用尽，约 ${until} 再试`;
      case 'external': return '等待确认外部作业';
      case 'jobs': return '等待外部作业结束：' + x.jobs.join('、');
      case 'deadline': return '有效期已过';
      case 'session-folder': return '会话目录与登记的项目不符，请核对目录';
      case 'conflict': return '检测到其他窗口同时使用该会话，已暂停自动续跑';
      case 'clock': return '检测到系统时间回退，等待时间恢复正常';
      case 'disabled': case 'untracked': return '已停止跟踪';
      default: return g.gate.text;
    }
  }

  // 'ok' done, 'run' active, 'wait' waiting by itself, 'you' needs the user, 'off'
  function goalTone(g, x) {
    const code = g.gate.code;
    if (g.finished) return 'ok';
    if (!g.enabled || !x.enabled) return 'off';
    if (x.runs.some(r => r.goal === g.id && ['claimed', 'dispatching'].includes(r.status))) return 'run';
    if (['suspended', 'attempts', 'claimed', 'external', 'deadline', 'conflict', 'same'].includes(code)) return 'you';
    if (code === 'marker') return x.needs || (g.note && !QUIET_NOTES.includes(g.note.code)) ? 'you' : x.presence === 'busy' ? 'run' : 'wait';
    return code === 'result' ? 'run' : !g.monitor ? 'off' : code === 'busy' ? 'run' : 'wait';
  }

  function limitText(x, now = nowS()) {
    if (running(x)) return x.waiting ? `已暂停续跑，等待${windowName(x.waiting.kind)}恢复，约 ${clock(x.waiting.until, now)}` : '';
    const i = x.incident, g = x.resume;
    if (!i) return '';
    if (i.attempted || g.code === 'native') return '已检测到续跑尝试或会话活动，暂不重复启动，任务进展待核实';
    if (i.needs_input) return '工作未完成，还有待确认事项或后台任务，暂不续跑';
    if (i.native === 'quota_auto_resume_stale') return '重置时电脑处于睡眠状态，Claude Code 正等待你在原会话按回车';
    if (i.cause === 'suspected' && !x.checkpoint) return '疑似因额度提前收尾，仍有工作未完成，暂不自动续跑';
    const auto = x.goals.some(y => y.monitor && !y.completed), until = clock(g.until, now);
    if (x.checkpoint && g.code === 'checkpoint') return checkpointText(x.checkpoint);
    const what = (i.cause === 'reported' || x.checkpoint) && !i.reset_at ? '回复提到额度中断，工作未完成' : i.kind === 'transient' ? '遇到临时限流' : i.cause === 'wrapup' ? `${windowName(i.kind)}即将用尽，已记录进度` : `${windowName(i.kind)}已用尽`;
    const reset = i.reset_at && i.kind !== 'transient' ? (i.reset_at > now ? `，${clock(i.reset_at, now)} 重置` : i.confirmed ? '，已确认恢复' : '，重置时间已到，尚未确认') : '';
    const say = {
      'session-folder': '，会话目录与登记的项目不符，已暂停续跑',
      checkpoint: '，阶段总结或官方额度证据不足，暂停续跑',
      tracking: '，仅监控额度，不送审',
      open: '，会话未关闭，请在原窗口继续', observe: '，恢复后仅提醒', 'native-off': '，Claude Code 已停止等待', 'no-reset': '，重置时间尚未确认', 'goals-done': '，目标都已完成，不需要继续',
      'resume-cap': '，已达到连续续跑次数上限', external: '，等待确认外部作业', jobs: '，等待外部作业结束', deadline: '，有效期已过', conflict: '，其他窗口正在使用该会话', claimed: '，上次自动续跑失败',
    }[g.code];
    if (say) return what + reset + say;
    if (!auto) return what + reset + '，监控已关闭，不会自动继续';
    return what + reset + ({
      ready: '，即将自动续跑', grace: `，约 ${until} 核对额度和会话状态`, unconfirmed: '，正在确认额度是否恢复', 'native-first': `，等待 Claude Code 自动恢复，将于 ${until} 再次检查`, 'idle-check': `，将于 ${until} 再次检查原会话是否持续空闲`,
      busy: '，会话正在运行', running: '，等待其他续跑任务结束', spacing: `，${until} 后继续`, budget: `，已达到每日续跑次数上限，${until} 后继续`, cooldown: `，约 ${until} 继续`, 'used-up': `，约 ${until} 继续`, owner: '，会话正由终端进程管理', clock: '，检测到系统时间回退，等待时间恢复正常',
    }[g.code] ?? `（${g.text}）`);
  }

  // ------------------------------------------------ finished steps

  function runText(r) {
    const reason = r.reason ? problem(r.reason, r).replace(/。$/, '') : '';
    if (r.action === 'resume') {
      const base = {submitted: '原进程已接收续跑并结束本轮，任务进展待核实', claimed: '准备自动续跑', dispatching: r.how === 'mod' ? '正在原进程续跑' : '正在自动续跑', recovered: r.denied?.length ? '后台运行遇到权限拒绝，请核对权限' : '本次自动续跑已结束', partial: '自动续跑已中断', failed: '自动续跑失败', stopped: '自动续跑已停止', uncertain: '自动续跑结果不明'}[r.status] || r.status;
      const notice = r.how === 'idle' ? (r.status === 'dispatching' ? '，请勿在原窗口发消息' : r.status === 'recovered' ? '，重新打开原会话查看进展' : '') : '';
      return base + notice + (reason && r.reason !== 'stopped' ? '：' + reason : '') + (r.denied?.length ? `（因权限不足已跳过：${r.denied.join('、')}）` : '');
    }
    const base = {claimed: '准备审阅', dispatching: '正在审阅', reviewed: '审阅结论：' + VERDICT[r.verdict], failed: '审阅失败', hold: '没有送审', stopped: '审阅已停止', uncertain: '审阅结果不明', handoff_ready: '审阅包已备好', queued_unverified: '已排入 Codex 会话，请到 Codex 确认'}[r.status] || r.status;
    return base + (reason && r.reason !== 'stopped' ? '：' + reason : '');
  }

  // ------------------------------------------------ what waits for the user

  const DUE = {
    observe: '额度已恢复，可继续此会话。', open: '额度已恢复，会话未关闭，请在原窗口继续。', busy: '额度已恢复，会话正在运行。', 'resume-cap': '额度已恢复。已达到连续续跑次数上限，请核对进度后手动继续。',
    budget: '额度已恢复，已达到每日自动续跑次数上限。', claimed: '额度已恢复，但上次自动续跑失败。', external: '额度已恢复，请确认外部作业状态。', jobs: '额度已恢复，等待外部作业结束。', 'native-off': '额度已恢复，Claude Code 已停止等待。',
  };
  // Returns the sentence and the buttons: [label, action name understood by the webview, extra arguments]
  function attention(a, x, now = nowS()) {
    const g = x?.goals.find(y => y.id === a.goal), name = g ? `「${g.title || g.id}」` : '';
    const go = ['在 Claude Code 中打开', 'claude', {prompt: ''}], proceed = ['继续这个会话', 'claude', {prompt: '额度已经恢复。请先核对上次停下的位置和现有文件，再从那里继续，不要重复已完成的步骤。'}];
    switch (a.code) {
      case 'hooks': return [(a.project ? `会话目录 ${a.root} 的 ` : '') + `Hook ${HOOKS[a.state] || '异常'}，收不到会话事件，监控不会生效。`, a.state === 'gone' ? [] : [['查看并安装 Hook', 'hooks', {root: a.root, ...(a.project ? {project: a.project} : {})}]]];
      case 'continue': return [DUE[a.why] || '额度已恢复，可继续此会话。', [proceed, ...(a.why === 'open' ? [['以后改为在副本中自动继续', 'fork']] : []), ...(a.why === 'external' ? [['没有外部作业，或都已登记', 'external']] : [])]];
      case 'usage-incomplete': return ['额度报告缺少对应窗口或重置时间，暂不续跑。稍后会再次核对。', [['读取额度', 'usage'], go]];
      case 'usage-budget': return ['额度读取次数已用完，尚未确认恢复。可以手动读取一次。', [['读取额度', 'usage'], go]];
      case 'session-folder': return ['会话目录与登记的项目不符，已暂停自动操作。请在实际工作目录打开会话并刷新。', []];
      case 'resume-stopped': return ['上次续跑已中断。' + problem(a.why), [go]];
      case 'evidence-changed': return [name + '验收文件已经变化，请让 Claude 重新核对并给出完成行。', [go]];
      case 'usage-unknown': return ['无法确认额度恢复，已暂停续跑。', [['读取额度', 'usage'], go]];
      case 'reported-limit': return ['回复提到额度中断，工作未完成。尚无官方额度读数佐证，暂不续跑。', [['读取额度', 'usage'], go]];
      case 'suspected-checkpoint': return ['疑似因额度提前收尾，工作未完成。尚无明确的限额事件，不自动续跑。', [go]];
      case 'native-waiting': return ['重置时电脑长时间休眠。请在原会话按回车确认，监控器不会代为继续。', [go]];
      case 'checkpoint-input': return ['工作未完成，还有待确认事项或后台任务，请先在原会话核对。', [go]];
      case 'checkpoint-hold': return ['阶段总结的中断证据不足或预检不可用，请在原会话核对。', [go]];
      case 'native-stopped': return ['Claude Code 停止了等待，需要你确认下一次重置时间。', [['填写重置时间', 'arm'], go]];
      case 'reset-unknown': return ['已达到额度上限，尚未获取重置时间。', [['读取额度', 'usage'], ['填写重置时间', 'arm']]];
      case 'waiting': {
        if (a.needs === 'permission review') {
          const names = x?.runs.find(r => r.action === 'resume')?.denied?.join('、');
          return [`后台续跑时有操作被拒绝${names ? '（' + names + '）' : ''}。请重新打开原会话核对，暂不自动重试。`, [go]];
        }
        return [`请${NEEDS[a.needs] || '处理'}。`, [go]];
      }
      case 'silent': return ['会话正在运行，但尚未收到事件，请检查 Hook 配置。', [['检查 Hook', 'hooks', {root: x?.root}]]];
      case 'unfinished': {
        const r = x?.runs.find(y => y.id === a.action);
        return [`${r ? runText(r) : '自动续跑已结束'}。目标还没有完成。`, [['回到会话继续', 'claude', {prompt: '请先核对目标和现有文件，再从上次停下的位置继续，直到目标全部满足。'}]]];
      }
      case 'conflict': return ['检测到其他窗口同时使用该会话，已暂停自动续跑。请核对两边的改动。', [go, ['停止跟踪', 'disable']]];
      case 'blocked': return [`${a.step === 'resume' ? '自动续跑' : name + '审阅'}启动失败：${problem(a.why, a)}`, [['现在重试', 'unblock']]];
      case 'verdict': return [`${name}${a.verdict === 'rework' ? 'Codex 认为需要修改。' : 'Codex 无法下结论，需人工确认。'}`, [['查看意见', 'report', {action: a.action}], ['带回 Claude 修改', 'rework', {action: a.action}], ['我认为已完成', 'accept']]];
      case 'handoff': return [`${name}${{gui: '审阅包已备好，请在 Codex 里审阅。', 'gui-queue': '已排入 Codex 会话，请到 Codex 看结论。', dot: '审阅包已备好。'}[a.how]}`,
        [a.how === 'dot' ? ['打开审阅包', 'packet', {action: a.action}] : ['在 Codex 中打开', 'codex', {action: a.action}], ['已通过，结束目标', 'accept']]];
      case 'review-stopped': {
        const r = x?.runs.find(y => y.id === a.action);
        return [`${name}${r ? runText(r) : '上次审阅没有完成'}。`, r?.reason === 'credential' ? [['我检查过了，仍然送审', 'retry', {allow_flagged: true}]] : [['重新送审', 'retry']]];
      }
      case 'confirm': return [`${name}完成结果待核对，结论还成立吗？`, [['仍然成立，送审', 'confirm'], go]];
      case 'attempts': return [`${name}已达到审阅次数上限。`, [['再审一次', 'retry']]];
      case 'external': return [`${name}外部作业状态未确认，暂不启动自动步骤。`, [['没有外部作业，或都已登记', 'external']]];
      case 'deadline': return [`${name}有效期已过。`, [['延长 3 天', 'extend'], ['停止跟踪', 'disable']]];
      case 'marker': return [`${name}${noteText(a.note)}。`, [['让 Claude 补齐', 'claude', {prompt: `目标「${g?.title || a.goal}」还没有被确认完成：${noteText(a.note)}。请核对并补齐，全部满足后在回复最后单独一行给出：\n${g?.marker || ''}`}]]];
      default: return [a.code, []];
    }
  }

  // ------------------------------------------------ self-check

  const CHECK = {
    timezone: '时区数据', python: 'Python', tool: '命令行部分', claude: 'Claude Code', 'claude-login': 'Claude Code 登录', codex: 'Codex', 'codex-login': 'Codex 登录', list: '会话列表', usage: '额度读取', isolation: '审阅隔离', hooks: '项目 Hook', 'hook-errors': 'Hook 运行',
  };
  function checkText(c, now = nowS()) {
    switch (c.id) {
      case 'timezone': return c.ok ? ['可用', ''] : ['缺少 IANA 数据', '按本机时间解析，请核对系统时区'];
      case 'python': return [c.version, c.ok ? '' : '需要 3.10 或更新'];
      case 'tool': return [c.version, c.ok ? '' : '自检没有通过，请重新安装'];
      case 'claude': case 'codex': return [c.version || '', c.ok ? '' : c.code ? problem(c.code) : c.least ? `自动续跑需要 ${c.least} 或更新` : '读不到版本'];
      case 'claude-login': return [c.ok ? '已登录' : '', c.ok ? '' : '请在终端运行 claude 并登录'];
      case 'codex-login': return [c.ok ? '已登录' : '', c.ok ? '' : '请在终端运行 codex login'];
      case 'list': return [c.ok ? `正在运行 ${c.count} 个会话` : '', c.ok ? '' : 'Claude Code 没有返回会话列表，自动续跑会等待'];
      case 'usage': return [c.at ? `上次读取 ${clock(c.at, now)}` : '暂无读取记录', c.code ? problem(c.code) : ''];
      case 'isolation': return [c.ok ? '审阅时只能读审阅包' : '', c.ok ? '' : '无法将 Codex 的读取范围限制在审阅包内，建议选择「只准备审阅包」'];
      case 'hooks': return [HOOKS[c.state] + (c.last ? `，最近事件 ${clock(c.last, now)}` : c.ok ? '，尚未收到事件' : ''), c.ok ? '' : '点「查看并安装」处理'];
      case 'hook-errors': return [c.ok ? '24 小时内没有错误' : `24 小时内有 ${c.count} 次错误`, c.ok ? '' : `最近一次：${c.last?.error || ''}`];
      default: return ['', ''];
    }
  }

  const LIMIT = {
    resume_per_session: ['每个会话最多连续自动续跑', '次', '你发新消息后重新计数。Claude Code 自带的自动继续也是最多 3 次。'], resume_per_day: ['每天最多自动续跑', '次', '所有会话合计。'],
    resume_gap_minutes: ['两次自动续跑至少间隔', '分钟', ''], wait_hours: ['再次达到上限时最长等待', '小时', '超时后结束本次续跑，待额度恢复后重新启动。'],
    review_per_day: ['每天最多自动审阅', '次', ''], review_parallel: ['同时进行的审阅', '个', ''], review_attempts: ['每个目标最多审阅', '次', '可以随时手动再审。'],
    wrap_five_hour: ['5 小时额度收尾提醒阈值', '%', '100 表示不提醒。'], wrap_seven_day: ['本周额度收尾提醒阈值', '%', '100 表示不提醒。'], usage_per_day: ['每天最多读取额度', '次', '读取不消耗额度。'],
  };

  const EVENT = {
    checkpoint: '阶段总结预检',
    enroll: '添加监控', SessionStart: '会话开始', UserPromptSubmit: '收到新消息', Stop: '回复结束', StopFailure: '回复中断', SessionEnd: '会话关闭', Interrupt: '手动中断回复', Notification: '官方额度通知', PostToolBatch: '发送收尾提醒或目标说明',
    'mod-started': '原进程已开始新一轮', 'mod-blocked': '已拦截过期或重复的续跑请求',
    'claim-released': '上次准备中断，已释放名额', 'progress-by-list': '官方列表显示会话已在工作',
    'claim-resume': '准备自动续跑', 'dispatch-resume': '开始自动续跑', 'result-resume': '自动续跑结束', 'claim-review': '准备审阅', 'dispatch-review': '开始审阅', 'result-review': '审阅结束', forked: '在副本中继续',
    'limit-signal': '官方额度信号', 'arm-reset-from-official-display': '填写重置时间', job: '外部作业', confirmed: '你确认结论成立', accepted: '你认定目标完成', retry: '重新送审', closed: '标记为已关闭', 'closed-by-list': '官方列表显示已关闭', disabled: '停止跟踪', monitor: '监控开关',
    options: '修改会话设置', rules: '修改目标规则', 'owner-start': '自动续跑占用会话', 'owner-exit': '自动续跑释放会话', 'owner-lost': '自动续跑进程已退出', 'process-gone': '进程已退出', unblock: '重试',
  };
  function eventText(e, name = id => id) {
    const d = e.detail || {}, more = [];
    if (d.mod || d.how === 'mod') more.push('原进程 Mod');
    else if (d.watcher) more.push('监控器启动的 CLI');
    else if (d.client === 'claude-vscode') more.push('VS Code 客户端');
    else if (d.client) more.push(d.client);
    if (e.event === 'Notification') more.push(({quota_auto_resume_fired: '官方尝试续跑', quota_auto_resume_stale: '等待按回车', quota_auto_resume_disabled: '官方停止等待'})[d.type] || '额度通知');
    if (d.suspected_checkpoint) more.push('疑似因额度提前收尾');
    if (e.event === 'StopFailure') more.push(d.error === 'rate_limit' ? windowName(d.kind) + '已用尽' : d.error);
    if (d.goals && !Array.isArray(d.goals)) for (const [id, code] of Object.entries(d.goals)) more.push(name(id) + '：' + (code === 'accepted' ? '已完成' : noteText({code})));
    if (d.goal) more.push(name(d.goal));
    if (d.job) more.push(d.job + (d.start ? ' 开始' : ' 结束'));
    if (typeof d.on === 'boolean') more.push(d.on ? '已开启' : '已暂停');
    if (d.foreign) more.push('来自另一个窗口');
    return (EVENT[e.event] || e.event) + (more.length ? ' · ' + more.join('，') : '');
  }

  function checkpointText(cp) {
    const state = {
      pending: cp.pending ? '等待网关判定，请保持已配置网关的 VS Code 开启' : '判定已过期或已停用',
      sensitive: '回复可能含凭据，未发送', checking: '网关判定中', blocked: '有待确认事项或后台状态不明', stale: '会话或配置已变化',
      error: '网关未返回有效判定', 'no-gateway': '未配置网关', hold: '低于阈值或需人工核对',
      accepted: cp.full ? '已取得满额证据，仍须核对恢复和会话状态' : '缺少及时的官方满额证据'
    }[cp.state] || '待核对';
    return '阶段总结 · ' + (cp.score == null ? '' : '评分 ' + cp.score + '，阈值 ' + cp.minimum + ' · ') + state;
  }

  Object.assign(root, {checkpointText, unstarted, running, stateText, clock, span, windowName, problem, goalText, goalTone, limitText, runText, attention, checkText, noteText, eventText, MODE, PERMISSION, REVIEW, VERDICT, PRESENCE, NEEDS, HOOKS, CHECK, LIMIT, PROBLEM, EVENT, DUE});
})(typeof module === 'object' && module.exports ? module.exports : (globalThis.texts = {}));
