/**
 * HLEditor 인박스 트리거 — Google Apps Script
 *
 * Drive의 HLEditor/01_inbox(·01_inbox_2d)에 영상이 있으면 Kaggle 커널을 실행(push)한다.
 * 설계: MOBILE_PLAN.md 3-3 · 설치: kaggle_runner/INBOX_SETUP.md
 *
 * 스크립트 속성 (프로젝트 설정 → 스크립트 속성):
 *   필수  KAGGLE_USERNAME, KAGGLE_API_TOKEN, ROOT_FOLDER_ID, NTFY_TOPIC
 *   선택  KERNEL_SLUG (기본 hleditor-inbox), SECRETS_DATASET (기본 hl-secrets),
 *         FAST_DAYS (기본 "7,1" — 1=월 … 7=일, 이 요일엔 5분마다·나머지는 1시간마다 확인),
 *         NOTIFY_START (1이면 Kaggle을 시작할 때 "처리 시작" 알림도 보낸다. 기본 꺼짐 —
 *         영상을 여러 개 올리는 중에 일찍 오면 다 올라간 줄 알고 헷갈리기 때문),
 *         UPLOAD_QUIET_MIN (기본 20 — 00_upload에 새 영상이 이만큼(분) 안 올라오면 "옮겨 주세요" 알림. 0이면 끔),
 *         KICK_KEY (실행 링크 doGet을 배포할 때만),
 *         REVIEW_URL (검토 페이지 웹 앱 주소 — "접근: 나만"으로 배포한 것. 자동 게시 알림을 누르면 열린다)
 *
 * 처음 한 번 installTrigger()를 실행하면 5분 간격 트리거가 걸린다.
 * 검토 페이지(Review.html)를 쓰려면 installDailyTrigger()도 한 번 실행한다(매일 09:00 자동 게시).
 * 검토 페이지·자동 게시·월간 설계: MONTHLY_PLAN.md Phase 2. 설치: kaggle_runner/INBOX_SETUP.md
 * 이 파일은 node kaggle_runner/apps_script/code_test.js 로 가짜 환경에서 시험한다.
 */

var KAGGLE_API = 'https://api.kaggle.com/v1/kernels.KernelsApiService/';
var NTFY_URL = 'https://ntfy.sh/';
var BOOTSTRAP_URL = 'https://raw.githubusercontent.com/sampark0626/HLEditor/main/kaggle_runner/kernel_bootstrap.py';
var UPLOAD = '00_upload';     // 업로드 대기 장소 — 다 올라온 것으로 보이면 알리고, 더 지나면 INBOX로 옮긴다
var INBOX = '01_inbox';
var INBOX_2D = '01_inbox_2d';
var VIDEO_EXT = /\.(mp4|mov|m4v|mkv|avi)$/i;
var BUSY_STATES = ['QUEUED', 'RUNNING', 'NEW_SCRIPT', 'CANCEL_REQUESTED'];
var TZ = 'Asia/Seoul';
var COOLDOWN_MIN = 10;       // push 직후엔 상태가 늦게 바뀔 수 있어 이 시간 동안 다시 push하지 않는다
var SLOW_INTERVAL_MIN = 55;   // FAST_DAYS가 아닌 요일의 확인 간격(5분 트리거 중 약 1시간에 한 번)
var BREAKER_LIMIT = 3;        // 연속 실패 이만큼이면 자동 실행을 멈춘다
var FLOW_EVERY_MIN = 50;      // 한울타리 사이트에 같은 단계를 다시 알리는 간격 — 화면은 두 시간 넘게 소식이 없으면 멈춘 것으로 본다
var FLOW_URL = 'https://hanultari-vote.onrender.com';   // 문서에 주소를 안 적으면 이 주소 (platform_sync.py와 같다)
var REVIEW_VIEW_MIN = 120;    // 검토할 경기가 있으면 사이트의 목록을 이 간격으로 다시 보낸다(장면 사진 주소가 몇 시간짜리라)
var REVIEW_BODY_MAX = 200000; // 사이트가 한 번에 받는 크기(256KB)보다 넉넉히 작게
var TICK_ERROR_LIMIT = 2;     // 확인·실행 요청 자체가 이만큼 이어서 실패하면 알린다(한 번짜리 통신 오류는 넘긴다)

// raw GitHub에서 받지 못할 때 쓰는 kernel_bootstrap.py 사본 — 저장소 파일과 같게 유지한다
var BOOTSTRAP_FALLBACK = [
  'import subprocess',
  'import sys',
  '',
  'REPO_URL = "https://github.com/sampark0626/HLEditor.git"',
  'REPO_DIR = "/tmp/HLEditor"',
  '',
  'subprocess.run(["rm", "-rf", REPO_DIR], check=False)',
  'subprocess.run(["git", "clone", "--depth", "1", REPO_URL, REPO_DIR], check=True)',
  'sys.path.insert(0, REPO_DIR)',
  '',
  'from kaggle_runner import inbox_runner  # noqa: E402',
  '',
  'sys.exit(inbox_runner.main([]))',
  ''
].join('\n');

/** 시간 트리거와 실행 링크가 부르는 진입점. 결과는 실행 기록(로그)에 남기고 문자열로 돌려준다. */
function tick(opts) {
  var forced = !!(opts && opts.force === true);
  // 사이트에서 단장이 누른 검토·게시를 먼저 가져와 적용한다. 적용한 것이 게시면 확인 요일이 아니어도 바로 이어서 시작한다
  if (!forced && syncReview_()) forced = true;
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return log_('다른 확인이 진행 중입니다');
  try {
    var msg = tick_(forced);
    // 건너뛴 확인은 성공이 아니다 — 1시간마다 확인하는 요일에 오류 횟수가 지워지지 않게 그대로 둔다
    if (msg.indexOf('건너뜀') !== 0) clearTickErrors_();
    return log_(msg);
  } catch (e) {
    console.error(e);
    recordTickError_(e);
    return '오류: ' + (e && e.message ? e.message : e);
  } finally {
    lock.releaseLock();
  }
}

/** 편집기에서 함수를 실행하면 반환값은 안 보이고 로그만 보이므로, 결과를 로그에도 남긴다. */
function log_(msg) {
  console.log(msg);
  return msg;
}

function tick_(force) {
  var props = PropertiesService.getScriptProperties();
  var cfg = readConfig_(props);
  var now = new Date();

  if (!force && !isFastDay_(now, cfg.fastDays)) {
    var lastSlow = Number(props.getProperty('LAST_SLOW_CHECK_AT') || 0);
    if (now.getTime() - lastSlow < SLOW_INTERVAL_MIN * 60000) return '건너뜀: 확인 요일이 아님';
    props.setProperty('LAST_SLOW_CHECK_AT', String(now.getTime()));
  }

  var up = handleUploads_(props, cfg, now);
  var flow = function (stage, n) { sendFlow_(props, cfg.rootFolderId, now, stage, n, up); };

  var counts = countInbox_(cfg.rootFolderId);
  var total = counts.inbox + counts.inbox2d;
  // 검토 페이지의 게시·제목 변경 요청도 일거리다 — 인박스가 비어 있어도 커널을 띄워야 게시가 나간다(M10)
  var requests = countPendingRequests_(cfg.rootFolderId) + (props.getProperty('JUDGED_DUE') ? 1 : 0);
  var work = total + requests;
  var lastPush = props.getProperty('LAST_PUSH_AT');
  var outcomePending = !!lastPush && props.getProperty('OUTCOME_FOR') !== lastPush;
  if (work === 0 && !outcomePending) {
    flow(Number(props.getProperty('ERROR_STREAK') || 0) > 0 ? 'error' : 'idle', 0);
    return '새 영상 없음';
  }

  var status = kernelStatus_(cfg);
  recordOutcome_(props, status);
  if (status === 'BUSY') flow('working', total);
  if (work === 0) {
    if (status !== 'BUSY') flow(status === 'ERROR' ? 'error' : 'idle', 0);
    return '새 영상 없음';
  }
  if (status === 'BUSY') return '처리 중 — ' + describeWork_(total, requests) + '는 실행 중인 커널이 이어서 가져갑니다';
  if (lastPush && now.getTime() - Number(lastPush) < COOLDOWN_MIN * 60000) {
    flow('queued', total);
    return '방금 실행을 요청했습니다 — 잠시 뒤 다시 확인합니다';
  }
  if (Number(props.getProperty('ERROR_STREAK') || 0) >= BREAKER_LIMIT) {
    notifyBreakerOnce_(props, cfg);
    flow('error', total);
    return '연속 실패로 자동 실행이 멈춰 있습니다 — Kaggle 로그 확인 후 resetBreaker() 실행';
  }

  var useGpu = counts.inbox2d > 0;
  pushKernel_(cfg, useGpu);
  props.setProperty('LAST_PUSH_AT', String(now.getTime()));
  props.deleteProperty('JUDGED_DUE');            // 못 했으면 사이트가 다시 알려 준다
  flow('queued', total);
  // 업로드가 아직 진행 중일 수 있어 "영상 N개 확인"은 기본으로 보내지 않는다 — 알림은 처리가
  // 다 끝난 뒤 러너가 한 통만 보낸다. 필요하면 NOTIFY_START=1.
  if (cfg.notifyStart && total > 0) {
    notify_(cfg, '영상 ' + total + '개 확인 — 처리 시작',
            '올린 영상을 모두 처리한 뒤 완료 알림이 한 번 옵니다.' +
            (useGpu ? '\n2D 변환 요청이 있어 GPU로 실행합니다.' : ''), ['soccer']);
  }
  return describeWork_(total, requests) + ' 발견 — Kaggle 실행 요청함' + (useGpu ? ' (GPU)' : '');
}

/** "영상 2개" / "게시 요청 1건" / "영상 2개·게시 요청 1건" */
function describeWork_(total, requests) {
  var parts = [];
  if (total > 0 || requests === 0) parts.push('영상 ' + total + '개');
  if (requests > 0) parts.push('게시 요청 ' + requests + '건');
  return parts.join('·');
}

/**
 * 웹 앱 진입점 두 가지:
 *  - 실행 링크: 웹 앱으로 배포(실행 계정: 나, 접근: 모든 사용자)하고 ?key=KICK_KEY 로 부른다.
 *  - 검토 페이지: ?page=review[&date=YYYY-MM-DD]. 소유자 본인만 연다 — "접근: 나만"으로 따로 배포한 주소로.
 *    "모든 사용자" 배포에서는 로그인 정보가 없어 소유자 확인에서 거부된다.
 */
function doGet(e) {
  var params = (e && e.parameter) || {};
  if (params.page === 'review') return reviewPage_(params);
  var key = PropertiesService.getScriptProperties().getProperty('KICK_KEY');
  var given = params.key || '';
  var msg = (!key || given !== key) ? '거부됨: key가 맞지 않습니다' : tick({force: true});
  return ContentService.createTextOutput(msg);
}

function installTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'tick') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('tick').timeBased().everyMinutes(5).create();
  return log_('5분 간격 트리거를 설치했습니다');
}

/** 매일 09:00(한국 시간)에 dailyJobs를 부르는 트리거. 5분 tick 트리거와는 따로 관리한다(M15). */
function installDailyTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'dailyJobs') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('dailyJobs').timeBased().everyDays(1).atHour(9).nearMinute(0)
    .inTimezone(TZ).create();
  return log_('매일 09:00(' + TZ + ') 트리거를 설치했습니다');
}

function resetBreaker() {
  var props = PropertiesService.getScriptProperties();
  props.setProperty('ERROR_STREAK', '0');
  props.deleteProperty('BREAKER_NOTIFIED');
  return log_('자동 실행을 다시 켰습니다');
}

/** 편집기에서 수동 확인용: Kaggle 연결과 커널 상태 (처음엔 커널이 없어서 IDLE이 정상) */
function showStatus() {
  return log_('Kaggle 커널 상태: ' + kernelStatus_(readConfig_(PropertiesService.getScriptProperties())));
}

/** 편집기에서 수동 확인용: 인박스와 상관없이 CPU로 한 번 실행 — 영상이 없어도 연결 전체를 시험한다 */
function testPush() {
  var res = pushKernel_(readConfig_(PropertiesService.getScriptProperties()), false);
  return log_('Kaggle 실행 요청 성공: ' + JSON.stringify(res) +
              '\nkaggle.com → Code → hleditor-inbox 에서 2~5분 뒤 로그를 확인하세요.');
}

// ─── 내부 함수 ───────────────────────────────────────────────────────────
function readConfig_(props) {
  var p = props.getProperties();
  var missing = ['KAGGLE_USERNAME', 'KAGGLE_API_TOKEN', 'ROOT_FOLDER_ID', 'NTFY_TOPIC']
    .filter(function (k) { return !p[k]; });
  if (missing.length) throw new Error('스크립트 속성 누락: ' + missing.join(', '));
  return {
    user: p.KAGGLE_USERNAME,
    token: p.KAGGLE_API_TOKEN,
    rootFolderId: p.ROOT_FOLDER_ID,
    topic: p.NTFY_TOPIC,
    slug: p.KERNEL_SLUG || 'hleditor-inbox',
    secretsDataset: p.SECRETS_DATASET || 'hl-secrets',
    uploadQuietMin: minutes_(p.UPLOAD_QUIET_MIN, 20),
    uploadAutoMin: minutes_(p.UPLOAD_AUTO_MIN, 60),
    notifyStart: /^(1|true|yes|on)$/i.test(String(p.NOTIFY_START || '').trim()),
    fastDays: String(p.FAST_DAYS || '7,1').split(',')
      .map(function (s) { return Number(s.trim()); })
      .filter(function (n) { return n >= 1 && n <= 7; })
  };
}

function isFastDay_(now, fastDays) {
  var day = Number(Utilities.formatDate(now, 'Asia/Seoul', 'u'));  // 1=월 … 7=일
  return fastDays.indexOf(day) >= 0;
}

/** 분 단위 속성값. 비었거나 숫자가 아니면 기본값, 0이면 그 기능을 끈다. */
function minutes_(value, fallback) {
  var s = String(value === undefined || value === null ? '' : value).trim();
  var n = Number(s);
  return s === '' || !(n >= 0) ? fallback : n;
}

/**
 * 00_upload에 새 영상이 한동안 더 올라오지 않으면 알리고(uploadQuietMin), 더 지나면 01_inbox로 옮긴다(uploadAutoMin).
 * 큰 파일이 아직 올라가는 중인지 Drive에서는 알 수 없다. 2026-12-27에는 작은 파일들이 끝나고 39분 뒤에야 큰 파일이
 * 들어왔다 — 그 사이에 옮기면 경기 뒷부분만 따로 처리되므로 자동 시작은 알림보다 넉넉히 늦춘다.
 * 여기서 난 Drive 오류가 01_inbox 처리를 막으면 안 되므로 기록만 남긴다.
 * 돌려주는 값: 아직 00_upload에서 기다리는 영상 {count, startAt(자동 시작 예정 ms, 꺼져 있으면 0)} 또는 null — 사이트 화면용
 */
function handleUploads_(props, cfg, now) {
  if (!cfg.uploadQuietMin && !cfg.uploadAutoMin) return null;
  var up;
  try {
    up = uploadState_(cfg.rootFolderId);
  } catch (e) {
    console.warn('업로드 폴더 확인 실패: ' + e);
    return null;
  }
  if (up.count === 0) {
    props.deleteProperty('UPLOAD_REMINDED');
    props.deleteProperty('UPLOAD_MOVE_FAILED');
    return null;
  }
  var quietMs = now.getTime() - up.latest;
  if (cfg.uploadAutoMin && quietMs >= cfg.uploadAutoMin * 60000) {
    if (moveUploads_(props, cfg, now, up)) return null;
  }
  else if (cfg.uploadQuietMin && quietMs >= cfg.uploadQuietMin * 60000) remindUpload_(props, cfg, up);
  return {count: up.count, startAt: cfg.uploadAutoMin ? up.latest + cfg.uploadAutoMin * 60000 : 0};
}

/** 같은 묶음은 한 번만, 영상이 더 올라오면 다시 알린다. */
function remindUpload_(props, cfg, up) {
  if (Number(props.getProperty('UPLOAD_REMINDED') || 0) >= up.latest) return;
  var auto = cfg.uploadAutoMin
    ? Utilities.formatDate(new Date(up.latest + cfg.uploadAutoMin * 60000), TZ, 'HH:mm') : '';
  var sent = notify_(cfg, '영상 ' + up.count + '개가 업로드 폴더에 있습니다',
    (auto
      ? '새 영상이 더 올라오지 않으면 ' + auto + ' 이후에 자동으로 처리를 시작합니다.\n' +
        '다 올리셨으면 지금 00_upload의 영상을 01_inbox로 옮겨 바로 시작할 수도 있습니다.'
      : '다 올리셨으면 00_upload의 영상을 01_inbox로 옮겨 주세요. 옮겨야 하이라이트 제작이 시작됩니다.\n' +
        '아직 올리는 중이면 끝난 뒤에 옮기시면 됩니다.'),
    ['open_file_folder'], 'https://drive.google.com/drive/folders/' + up.folderId);
  if (sent) props.setProperty('UPLOAD_REMINDED', String(up.latest));
}

/**
 * 00_upload의 영상을 01_inbox로 옮긴다. 옮긴 뒤 처리 시작은 tick_의 나머지가 한다.
 * 커널이 돌고 있거나 방금 띄웠으면 다음 확인으로 미룬다 — 하나씩 옮기는 도중에 커널이 가져가면 나뉜 경기가 갈라진다.
 * Kaggle 상태 확인 오류는 그대로 던져 '자동 시작 오류' 알림으로 이어지게 한다. 다 옮겼으면 true.
 */
function moveUploads_(props, cfg, now, up) {
  var lastPush = Number(props.getProperty('LAST_PUSH_AT') || 0);
  if (lastPush && now.getTime() - lastPush < COOLDOWN_MIN * 60000) return;
  if (kernelStatus_(cfg) === 'BUSY') return;
  var moved = 0;
  try {
    var inbox = DriveApp.getFolderById(cfg.rootFolderId).getFoldersByName(INBOX).next();
    up.files.forEach(function (f) { f.moveTo(inbox); moved++; });
  } catch (e) {
    console.warn('01_inbox로 옮기기 실패: ' + e);
    if (props.getProperty('UPLOAD_MOVE_FAILED')) return;
    var told = notify_(cfg, '영상을 자동으로 옮기지 못했습니다',
      '영상 ' + up.count + '개 중 ' + moved + '개만 옮겼습니다. 00_upload에 남은 영상을 01_inbox로 옮겨 주세요.',
      ['warning'], 'https://drive.google.com/drive/folders/' + up.folderId);
    if (told) props.setProperty('UPLOAD_MOVE_FAILED', '1');
    return;
  }
  props.deleteProperty('UPLOAD_REMINDED');
  props.deleteProperty('UPLOAD_MOVE_FAILED');
  notify_(cfg, '영상 ' + moved + '개를 자동으로 옮겼습니다',
    '하이라이트 제작을 시작합니다. 모두 끝나면 알림을 보내 드립니다.', ['soccer']);
  return true;
}

/** 00_upload의 영상 파일들과 가장 늦게 올라온 시각(ms) */
function uploadState_(rootId) {
  var state = {count: 0, latest: 0, folderId: '', files: []};
  var folders = DriveApp.getFolderById(rootId).getFoldersByName(UPLOAD);
  if (!folders.hasNext()) return state;
  var folder = folders.next();
  state.folderId = folder.getId();
  var files = folder.getFiles();
  while (files.hasNext()) {
    var f = files.next();
    if (!isVideo_(f)) continue;
    state.count++;
    state.files.push(f);
    state.latest = Math.max(state.latest, f.getDateCreated().getTime());
  }
  return state;
}

function isVideo_(f) {
  return !f.isTrashed() &&
    (String(f.getMimeType()).indexOf('video/') === 0 || VIDEO_EXT.test(f.getName()));
}

function clearTickErrors_() {
  var props = PropertiesService.getScriptProperties();
  if (props.getProperty('TICK_ERRORS')) props.deleteProperty('TICK_ERRORS');
  if (props.getProperty('TICK_ERROR_NOTIFIED')) props.deleteProperty('TICK_ERROR_NOTIFIED');
}

/**
 * 확인이 이어서 실패하면 한 번 알린다. 정상으로 돌아왔다가 다시 실패하면 또 알린다.
 * ntfy 주제는 외부 서비스라 오류 전문은 보내지 않고 HTTP 번호까지만 싣는다 — 전문은 실행 기록에 있다.
 */
function recordTickError_(err) {
  try {
    var props = PropertiesService.getScriptProperties();
    var n = Number(props.getProperty('TICK_ERRORS') || 0) + 1;
    props.setProperty('TICK_ERRORS', String(n));
    var topic = props.getProperty('NTFY_TOPIC');
    if (n >= TICK_ERROR_LIMIT) sendFlow_(props, props.getProperty('ROOT_FOLDER_ID'), new Date(), 'error', 0, null);
    if (n < TICK_ERROR_LIMIT || !topic || props.getProperty('TICK_ERROR_NOTIFIED')) return;
    var http = String((err && err.message) || err).match(/HTTP (\d{3})/);
    var sent = notify_({topic: topic}, '하이라이트 자동 시작 오류',
      '새 영상 확인이나 Kaggle 실행 요청이 ' + n + '번 이어서 실패했습니다' + (http ? ' (HTTP ' + http[1] + ')' : '') + '.\n' +
      '몇 분마다 다시 시도합니다. 처리가 계속 시작되지 않으면 Apps Script의 실행 기록을 확인해 주세요.', ['warning']);
    if (sent) props.setProperty('TICK_ERROR_NOTIFIED', '1');
  } catch (e) {
    console.warn('오류 알림 실패: ' + e);
  }
}

/**
 * 지금 단계를 한울타리 사이트의 「하이라이트 처리 상태」로 보낸다. 단계가 바뀌면 바로, 그대로면 FLOW_EVERY_MIN마다.
 * 처리할 것이 없거나 멈춰 있어도 00_upload에 기다리는 영상이 있으면 그쪽을 보여준다(멈춤은 그대로 멈춤).
 * 화면용 소식일 뿐이라 어떤 오류도 밖으로 던지지 않는다. 키는 로그에 남기지 않는다.
 */
function sendFlow_(props, rootId, now, stage, videos, up) {
  try {
    var state = {stage: stage, videos: videos};
    if (stage === 'idle' && up) {
      state = {stage: 'upload', videos: up.count};
      if (up.startAt) state.startAt = new Date(up.startAt).toISOString();
    }
    var text = JSON.stringify(state);
    if (props.getProperty('FLOW_SENT') === text &&
        now.getTime() - Number(props.getProperty('FLOW_SENT_AT') || 0) < FLOW_EVERY_MIN * 60000) return;
    var site = platformDoc_(rootId);
    if (!site) return;
    var resp = UrlFetchApp.fetch(site.url + '/api/matches/flow', {
      method: 'post', contentType: 'application/json', headers: {'x-hl-key': site.key},
      payload: JSON.stringify({state: state}), followRedirects: false, muteHttpExceptions: true
    });
    if (resp.getResponseCode() !== 200) {
      console.warn('사이트에 처리 상태를 보내지 못했습니다: HTTP ' + resp.getResponseCode());
      return;
    }
    props.setProperty('FLOW_SENT', text);
    props.setProperty('FLOW_SENT_AT', String(now.getTime()));
  } catch (e) {
    console.warn('사이트에 처리 상태를 보내지 못했습니다');
  }
}

/** _state의 구글 문서 platform에서 {url, key}. 문서나 키가 없으면 null. 읽는 규칙은 platform_sync.py의 parse_doc과 같다. */
function platformDoc_(rootId) {
  var folders = DriveApp.getFolderById(rootId).getFoldersByName(STATE_FOLDER);
  if (!folders.hasNext()) return null;
  var files = folders.next().getFilesByName('platform');
  while (files.hasNext()) {
    var f = files.next();
    if (f.isTrashed() || f.getMimeType() !== 'application/vnd.google-apps.document') continue;
    var resp = UrlFetchApp.fetch('https://www.googleapis.com/drive/v3/files/' + f.getId() + '/export?mimeType=text%2Fplain', {
      headers: {Authorization: 'Bearer ' + ScriptApp.getOAuthToken()}, muteHttpExceptions: true
    });
    if (resp.getResponseCode() !== 200) return null;
    var url = '', key = '';
    resp.getContentText().replace(/\uFEFF/g, '').split(/[\s,]+/).forEach(function (raw) {
      var word = raw.replace(/^["'{}]+|["'{}]+$/g, '')
        .replace(/^(PLATFORM_KEY|PLATFORM_URL|HL_KEY|key|url|KEY|URL)[:=]/, '').replace(/^["'{}]+|["'{}]+$/g, '');
      if (word.indexOf('https://') === 0) url = url || word.replace(/\/+$/, '');
      else if (/^[A-Za-z0-9_\-]{16,}$/.test(word)) key = key || word;
    });
    return key ? {url: url || FLOW_URL, key: key} : null;
  }
  return null;
}

function countInbox_(rootId) {
  var root = DriveApp.getFolderById(rootId);
  return {inbox: countVideos_(root, INBOX), inbox2d: countVideos_(root, INBOX_2D)};
}

function countVideos_(root, name) {
  var folders = root.getFoldersByName(name);
  if (!folders.hasNext()) return 0;
  var files = folders.next().getFiles();
  var n = 0;
  while (files.hasNext()) {
    if (isVideo_(files.next())) n++;
  }
  return n;
}

/** 새 API 토큰(KGAT_…)은 Bearer, 예전 kaggle.json의 key는 아이디와 함께 Basic 인증으로 보낸다. */
function authHeader_(cfg) {
  if (cfg.token.indexOf('KGAT_') === 0) return 'Bearer ' + cfg.token;
  return 'Basic ' + Utilities.base64Encode(cfg.user + ':' + cfg.token);
}

function kaggle_(cfg, method, body) {
  var resp = UrlFetchApp.fetch(KAGGLE_API + method, {
    method: 'post',
    contentType: 'application/json',
    headers: {Authorization: authHeader_(cfg)},
    payload: JSON.stringify(body),
    muteHttpExceptions: true
  });
  var text = resp.getContentText();
  var json = null;
  try { json = JSON.parse(text); } catch (e) { json = null; }
  return {code: resp.getResponseCode(), text: text, json: json};
}

/** 'BUSY' | 'ERROR' | 'COMPLETE' | 'IDLE'(커널이 아직 없거나 취소됨) */
function kernelStatus_(cfg) {
  var res = kaggle_(cfg, 'GetKernelSessionStatus', {userName: cfg.user, kernelSlug: cfg.slug});
  // 아직 없는 커널을 조회하면 Kaggle은 404가 아니라 403 "Permission 'kernels.get' was denied"로
  // 답한다(2026-09-26 실측). 토큰이 틀린 경우는 이어지는 push가 자기 오류로 드러낸다.
  if (res.code === 404 || (res.code === 403 && /kernels\.get/.test(res.text))) return 'IDLE';
  if (res.code !== 200) {
    throw new Error('Kaggle 상태 조회 실패 (HTTP ' + res.code + '): ' + String(res.text).slice(0, 200));
  }
  var s = String((res.json && res.json.status) || '').toUpperCase();
  if (BUSY_STATES.some(function (b) { return s.indexOf(b) >= 0; })) return 'BUSY';
  if (s.indexOf('ERROR') >= 0) return 'ERROR';
  if (s.indexOf('COMPLETE') >= 0) return 'COMPLETE';
  return 'IDLE';
}

/** push 이후 처음 확인한 결과만 센다 — 같은 실행을 여러 번 세지 않게 */
function recordOutcome_(props, status) {
  var lastPush = props.getProperty('LAST_PUSH_AT');
  if (!lastPush || props.getProperty('OUTCOME_FOR') === lastPush) return;
  if (status === 'ERROR') {
    props.setProperty('ERROR_STREAK', String(Number(props.getProperty('ERROR_STREAK') || 0) + 1));
    props.setProperty('OUTCOME_FOR', lastPush);
  } else if (status === 'COMPLETE') {
    props.setProperty('ERROR_STREAK', '0');
    props.deleteProperty('BREAKER_NOTIFIED');
    props.setProperty('OUTCOME_FOR', lastPush);
  }
}

function pushKernel_(cfg, useGpu) {
  var body = {
    slug: cfg.user + '/' + cfg.slug,
    newTitle: cfg.slug,
    text: bootstrapText_(),
    language: 'python',
    kernelType: 'script',
    isPrivate: true,
    enableInternet: true,
    enableGpu: useGpu,
    datasetDataSources: [cfg.user + '/' + cfg.secretsDataset]
  };
  if (useGpu) body.machineShape = 'NvidiaTeslaT4';
  var res = kaggle_(cfg, 'SaveKernel', body);
  var j = res.json || {};
  var invalid = ['invalidTags', 'invalidDatasetSources', 'invalidCompetitionSources',
                 'invalidKernelSources', 'invalidModelSources']
    .filter(function (k) { return j[k] && j[k].length; });
  if (res.code !== 200 || j.error || invalid.length) {
    throw new Error('Kaggle 실행 요청 실패 (HTTP ' + res.code + ') ' + (j.error || '') + ' ' +
      invalid.map(function (k) { return k + '=' + JSON.stringify(j[k]); }).join(' ') +
      (res.json ? '' : String(res.text).slice(0, 200)));
  }
  return j;
}

function bootstrapText_() {
  try {
    var r = UrlFetchApp.fetch(BOOTSTRAP_URL, {muteHttpExceptions: true});
    var text = r.getContentText();
    if (r.getResponseCode() === 200 && text.indexOf('inbox_runner') >= 0) return text;
  } catch (e) {
    console.warn('kernel_bootstrap.py를 받지 못해 내장 사본을 씁니다: ' + e);
  }
  return BOOTSTRAP_FALLBACK;
}

/** click이 있으면 알림을 눌렀을 때 그 주소가 열린다(없으면 ntfy 앱이 본문을 복사한다 — M8). 보냈으면 true. */
function notify_(cfg, title, message, tags, click) {
  try {
    var payload = {topic: cfg.topic, title: title, message: message, tags: tags || []};
    if (click) payload.click = click;
    var resp = UrlFetchApp.fetch(NTFY_URL, {
      method: 'post',
      contentType: 'application/json',
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    });
    if (resp.getResponseCode() === 200) return true;
    console.warn('ntfy 알림 실패: HTTP ' + resp.getResponseCode());
    return false;
  } catch (e) {
    console.warn('ntfy 알림 실패: ' + e);
    return false;
  }
}

function notifyBreakerOnce_(props, cfg) {
  if (props.getProperty('BREAKER_NOTIFIED')) return;
  notify_(cfg, 'Kaggle 자동 실행 중지',
          'Kaggle 실행이 ' + BREAKER_LIMIT + '번 연속 실패해 자동 실행을 멈췄습니다. ' +
          'Kaggle 노트북 hleditor-inbox의 로그를 확인한 뒤 Apps Script에서 resetBreaker()를 실행해 주세요.',
          ['warning']);
  props.setProperty('BREAKER_NOTIFIED', '1');
}

// ═══ 검토 페이지 · 자동 게시 (MONTHLY_PLAN.md Phase 2) ═══════════════════════════
// 러너(Python)와 이 파일이 Drive `_state/`의 JSON으로 대화한다. 누가 무엇을 쓰는지는 상태로 나눈다(3-4):
//   pending → publish        이 파일(검토 페이지의 "게시" / dailyJobs의 자동 게시) — 대기열 requests.json은 이 파일만 쓴다
//   publish → running → published·auto_published·failed   러너(publish.py)
//   pending·게시 뒤의 태그(kind·opponent·attack_end·clip_tags …)   이 파일(검토 페이지)
// 규칙 표(sideOf_·monthlyEligible_·gameName_)는 kaggle_runner/tags.py·naming.py와 똑같아야 한다 —
// tests/data/tag_rules.json 하나를 pytest와 code_test.js가 같이 읽어 고정한다.

var STATE_FOLDER = '_state';
var REQUESTS_FILE = 'requests.json';
var GAMES_RE = /^games_(\d{4}-\d{2}-\d{2})_(.+)\.json$/;
var DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
var MONTH_RE = /^\d{4}-\d{2}$/;
var LABEL_RE = /^\d{1,3}경기$/;
var KIND_SCRIMMAGE = 'scrimmage';
var KIND_OPPONENT = 'opponent';
var KINDS = [KIND_SCRIMMAGE, KIND_OPPONENT];
var SCRIMMAGE_LABEL = '청백전';
var ATTACK = 'attack';
var DEFENSE = 'defense';
var FLIP_END = {building: 'tree', tree: 'building'};
var EDITABLE_STATES = ['pending', 'auto_published', 'published', 'failed'];   // publish·running은 러너가 읽는 중이라 고치지 않는다
var PUBLISHABLE_STATES = ['pending', 'failed'];                                // failed는 "다시 게시"
var PUBLISH_STATES = ['publish', 'running'];
var UNPUBLISHED = ['pending', 'publish', 'running'];                          // 게시 전 — 클립이 유일한 재료라 정리하지 않는다
var DONE_STATES = ['published', 'auto_published'];
var MAX_RETITLE_ATTEMPTS = 3;
var SHOT_TYPES = ['goal', 'shot', 'save'];
var RECENT_DAYS = 45;          // 검토 목록에 보여 주는 기간
var AUTO_LOOKBACK_DAYS = 14;   // dailyJobs가 자동 게시 대상을 찾는 기간
var OPPONENT_MAX = 40;
var TITLE_MAX = 100;
var FILENAME_MAX = 30;
var RECENT_OPPONENTS_KEY = 'RECENT_OPPONENTS';
var RECENT_OPPONENTS_MAX = 8;

// 월간 영상(Phase 3) — monthly_{YYYY-MM}.json: waiting_tags | build | running | done | failed
var MONTHLY_ACTIVE = ['build', 'running'];                     // 러너가 처리할 상태
var MONTHLY_REBUILDABLE = ['waiting_tags', 'done', 'failed'];  // "월간 다시 만들기"를 누를 수 있는 상태(문서가 없을 때도)
var MONTHLY_FILE_RE = /^monthly_(\d{4}-\d{2})\.json$/;
var MONTH_WAIT_DAYS = 7;       // 태깅을 이만큼 기다린 뒤에는 태깅 안 된 경기를 빼고 만든다
var MONTH_REMIND_DAYS = 3;     // 태깅 안 된 경기 재알림
// 클립 보관 기간 — retention.py의 같은 이름 상수와 tests/data/clip_rules.json이 기준이다. 러너는 이 값을 비밀값으로 못 바꾼다
// (Apps Script는 Kaggle 비밀값을 못 읽어 같은 날짜를 계산할 수 없다). 바꾸려면 세 곳을 함께 고친다.
var CLIP_KEEP_AFTER_DONE_DAYS = 7;   // 월간이 끝난 뒤 클립을 더 두는 날수
var CLIP_MAX_DAYS = 75;              // 월간이 안 끝나도 경기일로부터 이만큼이면 클립 정리
var CLIP_REMIND_DAYS = 7;            // 정리 이만큼 전에 알린다
var CLIP_REMINDED_KEY = 'CLIP_REMINDED';
var CLIP_REMINDED_MAX = 300;

// ─── 소유자 확인 ─────────────────────────────────────────────────────────────
/** 로그인한 사용자가 있고 스크립트 소유자(웹 앱 실행 계정)와 같을 때만 true. "모든 사용자" 배포에서는 이메일이 비어 거부된다. */
function isOwner_() {
  try {
    var user = Session.getActiveUser().getEmail();
    var me = Session.getEffectiveUser().getEmail();
    return !!user && user === me;
  } catch (e) {
    return false;
  }
}

function assertOwner_() {
  if (!isOwner_()) throw new Error('거부됨: 소유자 본인만 쓸 수 있습니다');
}

function reviewPage_(params) {
  if (!isOwner_()) {
    return ContentService.createTextOutput('거부됨: 소유자만 열 수 있습니다. "접근: 나만"으로 배포한 검토 페이지 주소로 여세요.');
  }
  var tpl = HtmlService.createTemplateFromFile('Review');
  // 주소의 값은 형식이 맞을 때만 페이지 스크립트에 싣는다(그대로 넣으면 스크립트 삽입이 된다)
  tpl.initial = JSON.stringify({
    date: DATE_RE.test(params.date || '') ? params.date : '',
    month: MONTH_RE.test(params.month || '') ? params.month : ''
  });
  return tpl.evaluate().setTitle('HLEditor 검토')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1')
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}

// ─── 규칙 (tags.py·naming.py와 같다) ─────────────────────────────────────────
function safeFilename_(text, maxLen) {
  var cleaned = String(text == null ? '' : text).replace(/[\/\\:*?"<>|\u0000-\u001f]/g, '_').trim();
  return cleaned.slice(0, maxLen == null ? FILENAME_MAX : maxLen).trim();
}

/** 경기 이름 `날짜-n경기[-상대|-청백전]`. forFile이면 상대 이름을 파일 이름용으로 다듬는다. */
function gameName_(date, label, kind, opponent, forFile) {
  var base = date + '-' + label;
  var suffix;
  if (kind === KIND_SCRIMMAGE || kind === SCRIMMAGE_LABEL) {
    suffix = SCRIMMAGE_LABEL;
  } else {
    suffix = String(opponent == null ? '' : opponent).trim();
    if (suffix && forFile) suffix = safeFilename_(suffix);
  }
  return (suffix ? base + '-' + suffix : base).slice(0, TITLE_MAX);
}

function clipTag_(game, idx) {
  var tags = game.clip_tags || {};
  return tags[String(idx)] || {};
}

function isRemoved_(game, idx) {
  return !!clipTag_(game, idx).removed;
}

/** 클립이 한울타리 공격('attack')인지 수비('defense')인지. 알 수 없으면 null. */
function sideOf_(clip, game) {
  var override = clipTag_(game, clip.idx).side_override;
  if (override === ATTACK || override === DEFENSE) return override;
  var end = clip.end, attackEnd = game.attack_end;
  if (!FLIP_END[end] || !FLIP_END[attackEnd]) return null;
  var sw = game.switch_at_idx;
  if (sw !== null && sw !== undefined && clip.idx >= sw) attackEnd = FLIP_END[attackEnd];   // "여기부터 반대"
  return end === attackEnd ? ATTACK : DEFENSE;
}

function isConceded_(clip, game) {
  return !!clipTag_(game, clip.idx).conceded && sideOf_(clip, game) === DEFENSE;
}

function isScrimmage_(game) {
  return game.kind === KIND_SCRIMMAGE || game.kind === SCRIMMAGE_LABEL;
}

/** 주간 영상 = 전부 − "잘못 잡힘". 팀·골대·실점으로는 아무것도 빼지 않는다. */
function weeklyClips_(clips, game) {
  return clips.filter(function (c) { return !isRemoved_(game, c.idx); });
}

/** 월간 대상: 청백전 전부, 다른 팀은 공격 + 실점 아닌 수비(판단 불가·태깅 안 됨은 제외). */
// AI 테마 판별만 잡은 클립(source "ai")은 월간에서 늘 뺀다 — 월간은 데시벨 중심(THEME_PLAN.md 3-6). 출처 없는 옛 클립은 "db".
function isAiOnly_(clip) {
  return (clip.source || 'db') === 'ai';
}

function monthlyEligible_(clips, game) {
  return weeklyClips_(clips, game).filter(function (c) {
    if (isAiOnly_(c)) return false;
    if (isScrimmage_(game)) return true;
    if (game.kind !== KIND_OPPONENT) return false;
    var side = sideOf_(c, game);
    return side === ATTACK || (side === DEFENSE && !isConceded_(c, game));
  });
}

// ─── _state 읽기·쓰기 ────────────────────────────────────────────────────────
function rootFolderId_() {
  var id = PropertiesService.getScriptProperties().getProperty('ROOT_FOLDER_ID');
  if (!id) throw new Error('스크립트 속성 누락: ROOT_FOLDER_ID');
  return id;
}

function stateFolder_(rootId) {
  var it = DriveApp.getFolderById(rootId).getFoldersByName(STATE_FOLDER);
  return it.hasNext() ? it.next() : null;
}

function requireState_() {
  var folder = stateFolder_(rootFolderId_());
  if (!folder) throw new Error('Drive HLEditor/_state 폴더가 없습니다 — 러너가 한 번도 실행되지 않았습니다');
  return folder;
}

function parseFile_(file) {
  try {
    return JSON.parse(file.getBlob().getDataAsString('UTF-8'));
  } catch (e) {
    return null;
  }
}

function readJson_(folder, name) {
  if (!folder) return null;
  var it = folder.getFilesByName(name);
  while (it.hasNext()) {
    var f = it.next();
    if (f.isTrashed()) continue;
    return parseFile_(f);
  }
  return null;
}

function writeJson_(folder, name, data) {
  var text = JSON.stringify(data);
  var it = folder.getFilesByName(name);
  while (it.hasNext()) {
    var f = it.next();
    if (f.isTrashed()) continue;
    f.setContent(text);
    return;
  }
  folder.createFile(name, text, 'application/json');
}

function labelNumber_(label) {
  return Number(String(label).replace(/\D/g, '')) || 0;
}

/** games_*.json을 날짜·경기 번호 순으로 읽는다. opts: {date, minDate} */
function listGames_(folder, opts) {
  var out = [];
  if (!folder) return out;
  var it = folder.getFiles();
  while (it.hasNext()) {
    var f = it.next();
    var m = GAMES_RE.exec(f.getName());
    if (!m || f.isTrashed()) continue;
    if (opts && opts.date && m[1] !== opts.date) continue;
    if (opts && opts.minDate && m[1] < opts.minDate) continue;
    var game = parseFile_(f);
    if (game) out.push(game);
  }
  out.sort(function (a, b) {
    return a.date < b.date ? -1 : a.date > b.date ? 1 : labelNumber_(a.label) - labelNumber_(b.label);
  });
  return out;
}

function gamesName_(date, label) { return 'games_' + date + '_' + label + '.json'; }
function clipsName_(date, label) { return 'clips_' + date + '_' + label + '.json'; }

function loadGame_(folder, date, label) {
  var game = readJson_(folder, gamesName_(date, label));
  if (!game) throw new Error('경기 기록이 없습니다: ' + date + ' ' + label);
  return game;
}

function saveGame_(folder, game) {
  writeJson_(folder, gamesName_(game.date, game.label), game);
}

function checkDate_(date) {
  if (!DATE_RE.test(String(date || ''))) throw new Error('날짜 형식이 맞지 않습니다: ' + date);
}

function checkKey_(date, label) {
  checkDate_(date);
  if (!LABEL_RE.test(String(label || ''))) throw new Error('경기 이름 형식이 맞지 않습니다: ' + label);
}

function withLock_(fn) {
  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    return fn();
  } finally {
    lock.releaseLock();
  }
}

/** 러너가 읽는 ISO 형식(2026-09-27T05:00:00+00:00) — 밀리초·Z 없이 쓴다. */
function nowIso_() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00');
}

function kstDate_(ms) {
  return Utilities.formatDate(new Date(ms), TZ, 'yyyy-MM-dd');
}

function parseTime_(text) {
  var t = Date.parse(String(text || ''));
  return isNaN(t) ? null : t;
}

// ─── 요청 대기열 (이 파일만 쓴다) ────────────────────────────────────────────
function addRequest_(folder, item) {
  var doc = readJson_(folder, REQUESTS_FILE) || {items: []};
  doc.items = doc.items || [];
  var exists = doc.items.some(function (it) {
    return it.type === item.type && it.date === item.date && (it.label || '') === (item.label || '') &&
      (it.month || '') === (item.month || '');
  });
  if (exists) return;
  item.id = Utilities.getUuid();
  item.at = nowIso_();
  doc.items.push(item);
  writeJson_(folder, REQUESTS_FILE, doc);
}

function needsRetitle_(game) {
  if (DONE_STATES.indexOf(game.status) < 0 || !game.tagged_at) return false;
  if (Number(game.retitle_attempts || 0) >= MAX_RETITLE_ATTEMPTS) return false;
  var tagged = parseTime_(game.tagged_at), done = parseTime_(game.retitled_at);
  return tagged !== null && (done === null || done < tagged);
}

/** 처리 여부는 대상 파일의 상태로 판단한다(러너는 대기열을 고치지 않는다). 모르는 종류는 끝난 것으로 본다. */
function requestDone_(folder, item) {
  if (item.type === 'monthly') {
    var m = readJson_(folder, monthlyName_(item.month));
    return !m || MONTHLY_ACTIVE.indexOf(m.status) < 0;       // build·running일 때만 일거리
  }
  if (item.type === 'publish') {
    return !listGames_(folder, {date: item.date}).some(function (g) {
      return PUBLISH_STATES.indexOf(g.status) >= 0;
    });
  }
  if (item.type === 'retitle') {
    var game = readJson_(folder, gamesName_(item.date, item.label));
    return !game || !needsRetitle_(game);
  }
  return true;
}

/** 아직 안 끝난 대기열 항목 수 — tick_이 일거리로 센다(M10). `_state`가 없으면 0. */
function countPendingRequests_(rootId) {
  var folder = stateFolder_(rootId);
  if (!folder) return 0;
  var doc = readJson_(folder, REQUESTS_FILE);
  var items = (doc && doc.items) || [];
  return items.filter(function (it) { return !requestDone_(folder, it); }).length;
}

// ─── 화면용 데이터 ───────────────────────────────────────────────────────────
function recentOpponents_() {
  try {
    var raw = PropertiesService.getScriptProperties().getProperty(RECENT_OPPONENTS_KEY);
    var list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list : [];
  } catch (e) {
    return [];
  }
}

function rememberOpponent_(name) {
  if (!name) return;
  var list = recentOpponents_().filter(function (n) { return n !== name; });
  list.unshift(name);
  PropertiesService.getScriptProperties().setProperty(
    RECENT_OPPONENTS_KEY, JSON.stringify(list.slice(0, RECENT_OPPONENTS_MAX)));
}

function cleanOpponent_(value) {
  return String(value == null ? '' : value).replace(/[\u0000-\u001f<>]/g, ' ').replace(/\s+/g, ' ')
    .trim().slice(0, OPPONENT_MAX);
}

function needsAttention_(game) {
  if (game.status === 'pending' || game.status === 'failed') return true;
  return game.status === 'auto_published' && !game.kind;          // 자동 게시된 뒤 아직 태깅 안 한 경기(늦은 태깅)
}

/** 클립 하나를 화면에 보낼 모양으로 — 공격/수비·월간 대상 여부는 서버가 계산해 화면은 그대로 그린다. */
function viewClip_(clip, game) {
  var cands = clip.cands || [];
  var shot = cands.filter(function (c) { return SHOT_TYPES.indexOf(String(c.type || '').toLowerCase()) >= 0; });
  var tag = clipTag_(game, clip.idx);
  var side = sideOf_(clip, game);
  return {
    idx: clip.idx, name: clip.name, fileId: clip.file_id, dur: clip.dur,
    srcStart: clip.src_start, end: clip.end || null,
    peak: cands.length ? cands[0].peak : null, shots: shot.length,
    side: side, sideOverride: tag.side_override || null,
    removed: !!tag.removed, conceded: !!tag.conceded && side === DEFENSE,
    monthly: monthlyEligible_([clip], game).length > 0,
    source: clip.source || 'db',      // db · db+ai(AI 전개를 앞에 붙임) · ai(AI만) — 검토 페이지의 배지, 영상에는 없다
    preview: 'https://drive.google.com/file/d/' + clip.file_id + '/preview',
    link: 'https://drive.google.com/file/d/' + clip.file_id + '/view'
  };
}

function viewGame_(game, clipsDoc) {
  var clips = (clipsDoc && clipsDoc.clips) || [];
  var weekly = weeklyClips_(clips, game);
  var eligible = monthlyEligible_(clips, game);
  var sum = function (list) { return list.reduce(function (s, c) { return s + Number(c.dur || 0); }, 0); };
  return {
    date: game.date, label: game.label, status: game.status,
    name: gameName_(game.date, game.label, game.kind, game.opponent),
    kind: game.kind || null, opponent: game.opponent || '', attackEnd: game.attack_end || null,
    switchAtIdx: game.switch_at_idx === undefined ? null : game.switch_at_idx,
    tagged: !!game.tagged_at, tagSource: game.tag_source || null, autoAt: game.auto_at || null,
    ytUrl: game.yt_url || null, error: game.error || null,
    editable: EDITABLE_STATES.indexOf(game.status) >= 0,
    publishable: PUBLISHABLE_STATES.indexOf(game.status) >= 0,
    hasEnd: clips.some(function (c) { return !!FLIP_END[c.end]; }),      // 골대 쪽 판별(L1) 결과가 있을 때만 골대 버튼을 보인다
    weeklyCount: weekly.length, weeklySec: Math.round(sum(weekly)),
    monthlyCount: eligible.length, monthlySec: Math.round(sum(eligible)),
    clipCount: clips.length,
    clips: clips.map(function (c) { return viewClip_(c, game); })
  };
}

// ─── 검토 페이지 서버 함수 (google.script.run으로 부른다 — 모두 소유자만) ──────
/** 검토가 필요한 경기와 최근 경기 목록. */
function reviewList() {
  assertOwner_();
  return listDays_();
}

function listDays_() {
  var folder = stateFolder_(rootFolderId_());
  var now = Date.now();
  var minDate = kstDate_(now - RECENT_DAYS * 86400000);
  // 월간 카드는 그달 경기 전부로 센다(45일 창으로 세면 경기 수·태깅 안 된 수가 실제보다 적게 보인다). 이번 달 + 지난 2달만 보여 주고,
  // 더 오래된 달은 목록에서 빠지지만 ?page=review&month=YYYY-MM 주소로는 열린다.
  var thisMonth = kstDate_(now).slice(0, 7);
  var firstMonth = previousMonth_(previousMonth_(thisMonth + '-01') + '-01');
  var monthFrom = firstMonth + '-01';
  var all = listGames_(folder, {minDate: monthFrom < minDate ? monthFrom : minDate});
  var games = all.filter(function (g) { return g.date >= minDate; });
  var days = [];
  games.forEach(function (g) {
    var day = days.length && days[days.length - 1].date === g.date ? days[days.length - 1] : null;
    if (!day) { day = {date: g.date, games: []}; days.push(day); }
    var attention = needsAttention_(g);
    var clipsDoc = attention ? readJson_(folder, clipsName_(g.date, g.label)) : null;
    day.games.push({
      label: g.label, status: g.status, name: gameName_(g.date, g.label, g.kind, g.opponent),
      kind: g.kind || null, tagged: !!g.tagged_at, attention: attention,
      clips: clipsDoc ? (clipsDoc.clips || []).length : null, autoAt: g.auto_at || null, ytUrl: g.yt_url || null
    });
  });
  days.reverse();                                    // 최근 날짜가 위로
  // 월간 영상: 경기가 있는 달마다 상태(태깅 대기·만드는 중·완료 …)와 태깅 안 된 경기 수
  var months = [], byMonth = {};
  all.forEach(function (g) {
    var m = g.date.slice(0, 7);
    if (m < firstMonth) return;
    if (!byMonth[m]) { byMonth[m] = {month: m, games: 0, untagged: 0}; months.push(byMonth[m]); }
    byMonth[m].games++;
    if (isUntagged_(g)) byMonth[m].untagged++;
  });
  months.forEach(function (m) {
    var d = readJson_(folder, monthlyName_(m.month));
    m.status = d ? d.status : 'none';
    m.ytUrl = (d && d.yt_url) || null;
  });
  months.reverse();
  return {today: kstDate_(now), days: days, months: months, opponents: recentOpponents_()};
}

/** 그날 경기들의 태깅 화면 데이터. */
function reviewGetDay(date) {
  assertOwner_();
  checkDate_(date);
  var folder = stateFolder_(rootFolderId_());
  var games = listGames_(folder, {date: date});
  return {
    date: date, opponents: recentOpponents_(),
    games: games.map(function (g) { return viewGame_(g, readJson_(folder, clipsName_(g.date, g.label))); })
  };
}

function toIdx_(value) {
  var n = Number(value);
  if (!isFinite(n) || n < 1 || Math.floor(n) !== n) throw new Error('클립 번호가 맞지 않습니다: ' + value);
  return n;
}

/**
 * 경기 단위 태그: kind(청백전/다른 팀) · opponent · attack_end(골대) · switch_at_idx("여기부터 반대").
 * 이미 올린 경기에서 이름이 바뀌면 제목 변경(retitle) 요청을 대기열에 넣고 러너를 깨운다.
 */
function reviewSetGame(date, label, fields) {
  assertOwner_();
  var result = setGame_(date, label, fields);
  if (result.retitle || result.kick) tick({force: true});
  return result.view;
}

/** 본인 확인은 부르는 쪽이 한다(검토 페이지 = assertOwner_, 사이트 = 단장 계정으로만 넣을 수 있는 요청함). */
function setGame_(date, label, fields) {
  checkKey_(date, label);
  return withLock_(function () {
    var folder = requireState_();
    var game = loadGame_(folder, date, label);
    if (EDITABLE_STATES.indexOf(game.status) < 0) {
      throw new Error('지금은 고칠 수 없습니다(상태: ' + game.status + ') — 게시가 끝난 뒤에 고치세요');
    }
    var f = fields || {};
    if ('kind' in f) {
      if (f.kind && KINDS.indexOf(f.kind) < 0) throw new Error('종류가 맞지 않습니다: ' + f.kind);
      game.kind = f.kind || null;
    }
    if ('opponent' in f) game.opponent = cleanOpponent_(f.opponent);
    if ('attack_end' in f) {
      if (f.attack_end && !FLIP_END[f.attack_end]) throw new Error('골대 값이 맞지 않습니다: ' + f.attack_end);
      game.attack_end = f.attack_end || null;
    }
    if ('switch_at_idx' in f) {
      var s = f.switch_at_idx;
      game.switch_at_idx = (s === null || s === undefined || s === '') ? null : toIdx_(s);
    }
    game.tagged_at = nowIso_();
    game.tag_source = 'manual';
    saveGame_(folder, game);
    if (game.kind === KIND_OPPONENT && game.opponent) rememberOpponent_(game.opponent);

    var retitle = false;
    if (DONE_STATES.indexOf(game.status) >= 0 && game.yt_url &&
        gameName_(game.date, game.label, game.kind, game.opponent) !== (game.yt_title || '')) {
      addRequest_(folder, {type: 'retitle', date: date, label: label});
      retitle = true;
    }
    // 월간이 태깅을 기다리는 중이었고 이 경기가 마지막 미태깅 경기였다면 바로 만들기 시작한다
    var kick = maybeStartMonthly_(folder, game.date.slice(0, 7));
    return {retitle: retitle, kick: kick, view: viewGame_(game, readJson_(folder, clipsName_(date, label)))};
  });
}

/**
 * 클립 하나의 태그: side_override('attack'|'defense'|null) · conceded(실점 — 수비 클립에서만) · removed(잘못 잡힘).
 * 주간 영상에서는 removed만 빠진다. conceded·side는 월간에만 쓰인다.
 */
function reviewTagClip(date, label, idx, tag) {
  assertOwner_();
  var one = {};
  one[toIdx_(idx)] = tag || {};
  return tagClips_(date, label, one, true);
}

/** 클립 여러 개의 태그 {번호: 태그}를 한 번에 저장한다. strict가 아니면 수비가 아닌 클립의 실점 표시는 오류 대신 뺀다. */
function tagClips_(date, label, patches, strict) {
  checkKey_(date, label);
  return withLock_(function () {
    var folder = requireState_();
    var game = loadGame_(folder, date, label);
    if (EDITABLE_STATES.indexOf(game.status) < 0) {
      throw new Error('지금은 고칠 수 없습니다(상태: ' + game.status + ') — 게시가 끝난 뒤에 고치세요');
    }
    var clipsDoc = readJson_(folder, clipsName_(date, label));
    var tags = {};
    Object.keys(game.clip_tags || {}).forEach(function (k) { tags[k] = game.clip_tags[k]; });
    Object.keys(patches).forEach(function (key) {
      var idx = toIdx_(key), patch = patches[key] || {};
      var clip = ((clipsDoc && clipsDoc.clips) || []).filter(function (c) { return c.idx === idx; })[0];
      if (!clip) throw new Error('클립 ' + idx + '번이 없습니다');
      var t = {}, current = tags[String(idx)] || {};
      Object.keys(current).forEach(function (k) { t[k] = current[k]; });
      if ('side_override' in patch) {
        if (patch.side_override === ATTACK || patch.side_override === DEFENSE) t.side_override = patch.side_override;
        else delete t.side_override;
      }
      if ('removed' in patch) { if (patch.removed) t.removed = true; else delete t.removed; }
      if ('conceded' in patch) { if (patch.conceded) t.conceded = true; else delete t.conceded; }

      tags[String(idx)] = t;
      var probe = {kind: game.kind, attack_end: game.attack_end, switch_at_idx: game.switch_at_idx, clip_tags: tags};
      if (t.conceded && sideOf_(clip, probe) !== DEFENSE) {
        if (patch.conceded && strict) throw new Error('실점은 수비 클립에서만 표시할 수 있습니다');
        delete t.conceded;                              // 수비가 아니게 바뀌었으면 실점 표시도 지운다
      }
      if (!Object.keys(t).length) delete tags[String(idx)];
    });
    game.clip_tags = tags;
    game.tagged_at = nowIso_();
    game.tag_source = 'manual';
    saveGame_(folder, game);
    return viewGame_(game, clipsDoc);
  });
}

/**
 * "게시": 검토를 마친 경기를 publish로 바꾸고 대기열에 넣은 뒤 러너를 깨운다.
 * 종류(청백전/다른 팀+상대 이름)를 안 골랐으면 거부한다. 실패(failed)한 경기는 "다시 게시".
 * labels가 비어 있으면 그날 게시할 수 있는 경기 전부.
 */
function reviewPublish(date, labels) {
  assertOwner_();
  var out = publishGames_(date, labels);
  if (out.started.length) out.tick = tick({force: true});
  return out;
}

function publishGames_(date, labels) {
  checkDate_(date);
  return withLock_(function () {
    var folder = requireState_();
    var games = listGames_(folder, {date: date});
    var wanted = (labels && labels.length) ? labels : games.filter(function (g) {
      return PUBLISHABLE_STATES.indexOf(g.status) >= 0;
    }).map(function (g) { return g.label; });
    var started = [], skipped = [];
    wanted.forEach(function (label) {
      var game = games.filter(function (g) { return g.label === label; })[0];
      var reason = null;
      if (!game) reason = '경기 기록이 없습니다';
      else if (PUBLISHABLE_STATES.indexOf(game.status) < 0) reason = '지금은 게시할 수 없는 상태입니다(' + game.status + ')';
      else if (KINDS.indexOf(game.kind) < 0) reason = '종류(청백전 / 다른 팀)를 먼저 고르세요';
      else if (game.kind === KIND_OPPONENT && !cleanOpponent_(game.opponent)) reason = '상대 팀 이름을 적어 주세요';
      if (reason) { skipped.push({label: label, reason: reason}); return; }
      game.status = 'publish';
      game.attempts = 0;                              // 사용자가 다시 누른 것 — 죽은 실행의 시도 횟수와 따로 센다
      game.error = null;
      game.tag_source = 'manual';
      if (!game.tagged_at) game.tagged_at = nowIso_();
      saveGame_(folder, game);
      started.push(label);
    });
    if (started.length) addRequest_(folder, {type: 'publish', date: date});
    return {started: started, skipped: skipped};
  });
}

/** 최근에 쓴 상대 이름(칩). */
function reviewRecentOpponents() {
  assertOwner_();
  return recentOpponents_();
}

/**
 * 클립 썸네일 주소 {파일 ID: 주소} — 검토 목록에서 장면을 눌러 보지 않아도 고를 수 있게.
 * Drive가 영상마다 만들어 두는 썸네일(thumbnailLink)을 크기만 바꿔 돌려준다. 이 주소는 서명된 임시 주소(몇 시간)라
 * 폰 사파리가 Drive 로그인 쿠키 없이도 <img>로 바로 연다(2026-12-06 확인). Drive가 아직 못 만든 클립은 빠진다.
 * 한 번에 THUMB_MAX개까지, 파일마다 Drive API를 나란히(fetchAll) 부른다.
 */
var DRIVE_FILES_URL = 'https://www.googleapis.com/drive/v3/files/';
var THUMB_MAX = 200;
var THUMB_SIZE = 'w640';

function reviewThumbs(fileIds) {
  assertOwner_();
  return thumbs_(fileIds);
}

function thumbs_(fileIds) {
  var ids = (fileIds || []).filter(function (id) { return /^[A-Za-z0-9_-]{10,200}$/.test(String(id)); });
  ids = ids.filter(function (id, i) { return ids.indexOf(id) === i; }).slice(0, THUMB_MAX);
  if (!ids.length) return {};
  var headers = {Authorization: 'Bearer ' + ScriptApp.getOAuthToken()};
  var responses = UrlFetchApp.fetchAll(ids.map(function (id) {
    return {url: DRIVE_FILES_URL + id + '?fields=thumbnailLink', headers: headers, muteHttpExceptions: true};
  }));
  var out = {};
  responses.forEach(function (res, i) {
    if (res.getResponseCode() !== 200) return;
    var link;
    try { link = JSON.parse(res.getContentText()).thumbnailLink; } catch (e) { return; }
    if (typeof link !== 'string' || link.indexOf('https://') !== 0) return;
    out[ids[i]] = /=s\d+$/.test(link) ? link.replace(/=s\d+$/, '=' + THUMB_SIZE) : link;
  });
  return out;
}

// ─── 매일 09:00 ─────────────────────────────────────────────────────────────
/**
 * 시간 트리거(installDailyTrigger)가 부른다.
 *  1) 자동 게시 시각(auto_at)이 지난 pending 경기를 publish로 바꾼다 — 검토 없이 전체 장면으로 올라간다.
 *     태그를 일부 눌러 둔 경기는 그 태그(잘못 잡힘·상대 이름)를 그대로 쓴다(tag_source=manual).
 *  2) 월간 영상(MONTHLY_PLAN.md 3-6): 매달 1일에는 지난달 월간을 만든다(태깅 안 된 경기가 있으면 태깅을 기다리며
 *     알린다). 기다리는 월간은 3일 뒤 재알림, 7일 뒤에는 태깅 안 된 경기를 빼고 만든다. 클립 정리 7일 전에 예고한다.
 *  3) 끝난 대기열 항목을 정리한다.
 *  4) 자동 게시·월간 시작이 있으면 러너를 깨운다. 자동 게시는 알림도 보낸다(누르면 검토 페이지 — 늦은 태깅).
 */
function dailyJobs() {
  try {
    var result = withLock_(dailyJobs_);
    if (result.names.length || result.kick) result.tick = tick({force: true});
    return log_('자동 게시 ' + result.names.length + '경기' +
      (result.names.length ? ' (' + result.names.join(', ') + ')' : '') +
      ' · 정리한 요청 ' + result.cleaned + '건' +
      (result.monthly.length ? ' · 월간: ' + result.monthly.join(', ') : ''));
  } catch (e) {
    console.error(e);
    return '오류: ' + (e && e.message ? e.message : e);
  }
}

function dailyJobs_() {
  var folder = stateFolder_(rootFolderId_());
  var result = {names: [], cleaned: 0, monthly: [], kick: false};
  if (!folder) return result;
  var now = Date.now();
  var minDate = kstDate_(now - AUTO_LOOKBACK_DAYS * 86400000);
  var dates = [];
  listGames_(folder, {minDate: minDate}).forEach(function (g) {
    var at = parseTime_(g.auto_at);
    if (g.status !== 'pending' || at === null || at > now) return;
    g.status = 'publish';
    g.tag_source = g.tagged_at ? 'manual' : 'auto';
    g.attempts = 0;
    g.error = null;
    saveGame_(folder, g);
    result.names.push(gameName_(g.date, g.label, g.kind, g.opponent));
    if (dates.indexOf(g.date) < 0) dates.push(g.date);
  });
  dates.forEach(function (d) { addRequest_(folder, {type: 'publish', date: d}); });

  // 월간 영상 — 1일에는 지난달 월간을 만들고, 기다리는 월간을 확인하고, 클립 정리를 예고한다
  var today = kstDate_(now);
  if (today.slice(8, 10) === '01') monthlyCreate_(folder, previousMonth_(today), result);
  monthlyCheckWaiting_(folder, now, result);
  clipExpiryReminders_(folder, now, result);

  var doc = readJson_(folder, REQUESTS_FILE);
  if (doc && doc.items) {
    var keep = doc.items.filter(function (it) { return !requestDone_(folder, it); });
    result.cleaned = doc.items.length - keep.length;
    if (result.cleaned) { doc.items = keep; writeJson_(folder, REQUESTS_FILE, doc); }
  }

  if (result.names.length) {
    try {
      var props = PropertiesService.getScriptProperties();
      var base = props.getProperty('REVIEW_URL');
      var click = base ? base + (base.indexOf('?') >= 0 ? '&' : '?') + 'page=review' +
        (dates.length === 1 ? '&date=' + dates[0] : '') : null;
      notify_(readConfig_(props), result.names.length + '경기를 검토 없이 자동 게시합니다',
              result.names.join('\n') + '\n\n게시가 끝나면 BAND 글 알림이 옵니다. ' +
              '상대팀·청백전은 나중에 태깅해도 제목에 반영됩니다(이 알림을 누르면 검토 페이지).',
              ['soccer'], click);
    } catch (e) {
      console.warn('자동 게시 알림 실패: ' + e);
    }
  }
  return result;
}

// ═══ 월간 영상 · 클립 정리 (MONTHLY_PLAN.md Phase 3) ═══════════════════════════════
// monthly_{YYYY-MM}.json 상태: waiting_tags(태깅을 기다림) → build(만들기 요청) → running → done | failed.
// waiting_tags·build와 done·failed → build("월간 다시 만들기")는 이 파일이 쓰고, running 이후는 러너(monthly.py)가 쓴다.
// 월간 영상에 넣을 장면 규칙은 위 monthlyEligible_(러너는 tags.py)이고, 장면 고르기·영상 만들기는 러너가 한다.

function monthlyName_(month) { return 'monthly_' + month + '.json'; }

function checkMonth_(month) {
  if (!MONTH_RE.test(String(month || ''))) throw new Error('달 형식이 맞지 않습니다: ' + month);
}

function korMonth_(month) { return month.slice(0, 4) + '년 ' + Number(month.slice(5, 7)) + '월'; }

function previousMonth_(dateStr) {
  var y = Number(dateStr.slice(0, 4)), m = Number(dateStr.slice(5, 7)) - 1;
  if (m < 1) { y -= 1; m = 12; }
  return y + '-' + ('0' + m).slice(-2);
}

/** 태깅 안 된 경기 = 경기 종류(청백전/다른 팀)가 없는 경기. 월간에는 한 장면도 못 들어간다. */
function isUntagged_(game) { return !game.kind; }

function gamesOfMonth_(folder, month) {
  return listGames_(folder, {minDate: month + '-01'}).filter(function (g) { return g.date.slice(0, 7) === month; });
}

function listMonthlies_(folder) {
  var out = [];
  if (!folder) return out;
  var it = folder.getFiles();
  while (it.hasNext()) {
    var f = it.next();
    var m = MONTHLY_FILE_RE.exec(f.getName());
    if (!m || f.isTrashed()) continue;
    var doc = parseFile_(f);
    if (doc) { doc.month = doc.month || m[1]; out.push(doc); }
  }
  return out;
}

function notifySafe_(title, message, tags, click) {
  try {
    notify_(readConfig_(PropertiesService.getScriptProperties()), title, message, tags, click);
  } catch (e) {
    console.warn('알림 실패: ' + e);
  }
}

function reviewLink_(query) {
  var base = PropertiesService.getScriptProperties().getProperty('REVIEW_URL');
  return base ? base + (base.indexOf('?') >= 0 ? '&' : '?') + 'page=review' + (query ? '&' + query : '') : null;
}

/** 월간을 만들 차례로 바꾸고 러너가 읽을 대기열에 넣는다. */
function startMonthly_(folder, doc) {
  doc.status = 'build';
  doc.attempts = 0;
  doc.error = null;
  writeJson_(folder, monthlyName_(doc.month), doc);
  addRequest_(folder, {type: 'monthly', month: doc.month});
}

/** 매달 1일: 지난달 월간 문서를 만든다. 태깅 안 된 경기가 있으면 waiting_tags로 기다리며 알리고, 없으면 바로 build. */
function monthlyCreate_(folder, month, result) {
  if (readJson_(folder, monthlyName_(month))) return;            // 이미 있다 — 같은 날 다시 불러도 한 번만
  var games = gamesOfMonth_(folder, month);
  if (!games.length) return;                                      // 경기가 없는 달은 만들지 않는다
  var untagged = games.filter(isUntagged_);
  var doc = {month: month, status: untagged.length ? 'waiting_tags' : 'build', picked: [], yt_url: null,
             drive_file_id: null, drive_link: null, done_at: null, attempts: 0, error: null,
             created_at: nowIso_(), reminded_at: null};
  writeJson_(folder, monthlyName_(month), doc);
  if (untagged.length) {
    result.monthly.push(month + ' 태깅 대기(' + untagged.length + '경기)');
    notifySafe_('태깅 안 된 경기 ' + untagged.length + '개',
      korMonth_(month) + ' 월간 하이라이트를 만들려면 경기 종류(청백전 / 다른 팀)를 태깅해 주세요. ' +
      '모두 태깅하면 바로 만들고, ' + MONTH_WAIT_DAYS + '일이 지나면 태깅 안 된 경기를 빼고 만듭니다.\n' +
      untagged.map(function (g) { return gameName_(g.date, g.label); }).join('\n'),
      ['warning'], reviewLink_('month=' + month));
  } else {
    addRequest_(folder, {type: 'monthly', month: month});
    result.kick = true;
    result.monthly.push(month + ' 만들기 시작');
  }
}

/** 태깅을 기다리는 월간: 모두 태깅됐거나 7일이 지나면 만들기 시작, 3일 뒤에는 한 번 재알림. */
function monthlyCheckWaiting_(folder, now, result) {
  listMonthlies_(folder).forEach(function (doc) {
    if (doc.status !== 'waiting_tags') return;
    var untagged = gamesOfMonth_(folder, doc.month).filter(isUntagged_);
    var created = parseTime_(doc.created_at);
    var age = created === null ? 0 : now - created;
    if (!untagged.length || age >= MONTH_WAIT_DAYS * 86400000) {
      startMonthly_(folder, doc);
      result.kick = true;
      result.monthly.push(doc.month + (untagged.length ? ' 태깅 안 된 ' + untagged.length + '경기를 빼고 만들기 시작' : ' 만들기 시작'));
    } else if (age >= MONTH_REMIND_DAYS * 86400000 && !doc.reminded_at) {
      doc.reminded_at = nowIso_();
      writeJson_(folder, monthlyName_(doc.month), doc);
      result.monthly.push(doc.month + ' 재알림');
      notifySafe_('태깅 안 된 경기 ' + untagged.length + '개 — ' + korMonth_(doc.month) + ' 월간 대기 중',
        (MONTH_WAIT_DAYS - Math.floor(age / 86400000)) + '일 안에 태깅하지 않으면 태깅 안 된 경기를 빼고 만듭니다.\n' +
        untagged.map(function (g) { return gameName_(g.date, g.label); }).join('\n'),
        ['warning'], reviewLink_('month=' + doc.month));
    }
  });
}

/** 방금 한 태깅이 마지막 미태깅 경기였으면(태깅 대기 중이던 월간) 바로 만들기 시작한다. 시작했으면 true. */
function maybeStartMonthly_(folder, month) {
  var doc = readJson_(folder, monthlyName_(month));
  if (!doc || doc.status !== 'waiting_tags') return false;
  if (gamesOfMonth_(folder, month).some(isUntagged_)) return false;
  doc.month = doc.month || month;
  startMonthly_(folder, doc);
  return true;
}

// ─── 클립 보관 규칙 (retention.py와 같다 — tests/data/clip_rules.json을 양쪽이 읽는다) ──────
function monthlyDoneMs_(doc) {
  return doc && doc.status === 'done' ? parseTime_(doc.done_at) : null;
}

/** 경기 클립이 정리되는 시각(ms): 경기일(KST 자정) + 75일, 월간이 끝났으면 그 뒤 7일과 중 이른 쪽. */
function clipExpiresAt_(gameDate, doneMs) {
  var cap = Date.parse(gameDate + 'T00:00:00+09:00') + CLIP_MAX_DAYS * 86400000;
  if (doneMs === null || doneMs === undefined) return cap;
  return Math.min(cap, doneMs + CLIP_KEEP_AFTER_DONE_DAYS * 86400000);
}

/**
 * 정리 7일 전 예고(MONTHLY_PLAN.md 3-8) — 월간이 아직 안 끝난 경기의 클립이 경기일 + 75일 상한으로 곧 정리될 때만 알린다.
 * 월간이 끝난 경기는 만료가 done + 7일이라 끝난 다음 날부터 "곧 정리됩니다"가 매번 울리므로 예고하지 않는다.
 * 경기마다 한 번만(스크립트 속성에 기억).
 */
function clipExpiryReminders_(folder, now, result) {
  var props = PropertiesService.getScriptProperties();
  var reminded = [];
  try { reminded = JSON.parse(props.getProperty(CLIP_REMINDED_KEY) || '[]'); } catch (e) { reminded = []; }
  var monthlies = {};
  listMonthlies_(folder).forEach(function (d) { monthlies[d.month] = d; });
  var due = [];
  var minDate = kstDate_(now - (CLIP_MAX_DAYS + 1) * 86400000);
  listGames_(folder, {minDate: minDate}).forEach(function (g) {
    if (UNPUBLISHED.indexOf(g.status) >= 0) return;               // 게시 전 경기의 클립은 정리하지 않는다
    var key = g.date + '_' + g.label;
    if (reminded.indexOf(key) >= 0) return;
    if (monthlyDoneMs_(monthlies[g.date.slice(0, 7)]) !== null) return;      // 월간이 끝난 경기는 예고하지 않는다
    var exp = clipExpiresAt_(g.date, null);                                    // 경기일 + 75일
    if (exp > now && exp - now <= CLIP_REMIND_DAYS * 86400000) due.push({key: key, game: g, exp: exp});
  });
  if (!due.length) return;
  var months = [];
  due.forEach(function (d) { var m = d.game.date.slice(0, 7); if (months.indexOf(m) < 0) months.push(m); });
  var first = Math.min.apply(null, due.map(function (d) { return d.exp; }));
  notifySafe_('경기 클립 ' + due.length + '개 묶음이 곧 정리됩니다',
    kstDate_(first).slice(5).replace('-', '/') + ' 무렵부터 클립이 휴지통으로 옮겨집니다. 월간 영상을 고쳐 다시 만들려면 ' +
    '그 전에 태깅하고 \'월간 다시 만들기\'를 누르세요.\n' +
    due.map(function (d) { return gameName_(d.game.date, d.game.label, d.game.kind, d.game.opponent); }).join('\n'),
    ['soccer'], months.length === 1 ? reviewLink_('month=' + months[0]) : reviewLink_(''));
  props.setProperty(CLIP_REMINDED_KEY, JSON.stringify(reminded.concat(due.map(function (d) { return d.key; }))
    .slice(-CLIP_REMINDED_MAX)));
  result.monthly.push('정리 예고 ' + due.length + '경기');
}

// ─── 월간 화면 서버 함수 (소유자만) ──────────────────────────────────────────
function viewMonthly_(doc) {
  if (!doc) return {status: 'none'};
  return {
    status: doc.status, ytUrl: doc.yt_url || null, driveLink: doc.drive_link || null, doneAt: doc.done_at || null,
    createdAt: doc.created_at || null, error: doc.error || null, attempts: Number(doc.attempts || 0),
    pickedCount: (doc.picked || []).length, durationSec: doc.duration_sec || null,
    canBuild: MONTHLY_ACTIVE.indexOf(doc.status) < 0
  };
}

/** 월간 화면: 그달 경기(태깅 여부·월간 대상 장면 수·클립이 정리됐는지)와 월간 상태. */
function reviewMonth(month) {
  assertOwner_();
  checkMonth_(month);
  var folder = stateFolder_(rootFolderId_());
  var games = gamesOfMonth_(folder, month);
  var monthly = viewMonthly_(readJson_(folder, monthlyName_(month)));
  if (monthly.status === 'none') monthly.canBuild = games.length > 0;
  return {
    month: month, monthly: monthly,
    untagged: games.filter(isUntagged_).length,
    games: games.map(function (g) {
      var clipsDoc = readJson_(folder, clipsName_(g.date, g.label));
      var clips = (clipsDoc && clipsDoc.clips) || [];
      return {date: g.date, label: g.label, name: gameName_(g.date, g.label, g.kind, g.opponent), kind: g.kind || null,
              tagged: !isUntagged_(g), status: g.status, clipCount: clips.length,
              monthlyCount: monthlyEligible_(clips, g).length, expired: !!(clipsDoc && clipsDoc.expired)};
    })
  };
}

/**
 * "월간 다시 만들기"(또는 지금 만들기): 태깅을 고친 뒤 눌러 새로 만든다. 태깅 대기 중이면 태깅 안 된 경기를 빼고 지금 만든다.
 * 이미 만드는 중이면 거부. 월간 문서가 없는 달도 경기가 있으면 만들 수 있다(1일 자동 생성을 놓쳤을 때).
 */
function reviewRebuildMonth(month) {
  assertOwner_();
  var out = rebuildMonth_(month);
  out.tick = tick({force: true});
  return out;
}

function rebuildMonth_(month) {
  checkMonth_(month);
  return withLock_(function () {
    var folder = requireState_();
    if (!gamesOfMonth_(folder, month).length) throw new Error(korMonth_(month) + '에 경기 기록이 없습니다');
    var doc = readJson_(folder, monthlyName_(month));
    if (doc && MONTHLY_ACTIVE.indexOf(doc.status) >= 0) throw new Error('이미 만드는 중입니다(상태: ' + doc.status + ')');
    doc = doc || {month: month, picked: [], yt_url: null, drive_file_id: null, drive_link: null, done_at: null,
                  created_at: nowIso_(), reminded_at: null};
    doc.month = month;
    startMonthly_(folder, doc);
    return {started: true};
  });
}

// ─── 한울타리 사이트의 검토 화면 ─────────────────────────────────────────────
// 사이트는 이 스크립트를 부를 수 없다. 그래서 5분 확인 때 이쪽에서 묻는다:
//   ① 검토 목록(view)이 바뀌었으면 보내고 ② 단장이 누른 요청(ops)을 받아 ③ 위의 같은 함수로 적용한 뒤 ④ 결과(done)와 새 목록을 돌려준다.
// 사이트는 단장 본인 계정의 요청만 받아 두고(match-routes.js isOwner), 연동 키가 맞을 때만 내준다.
// 무료 서버가 밤낮으로 깨어 있지 않게, 검토할 경기가 없는 날은 한 시간에 한 번만 묻는다.

/** 이어서 바로 확인(tick)해야 할 요청을 적용했으면 true. 사이트가 안 되더라도 영상 처리는 멈추지 않는다. */
function syncReview_() {
  var props = PropertiesService.getScriptProperties();
  var kick = false;
  try {
    var rootId = props.getProperty('ROOT_FOLDER_ID');
    if (!rootId) return false;
    var now = new Date();
    var fastDays = String(props.getProperty('FAST_DAYS') || '7,1').split(',').map(Number);
    var busy = props.getProperty('REVIEW_BUSY') === '1';
    var last = Number(props.getProperty('REVIEW_SYNC_AT') || 0);
    if (!busy && !isFastDay_(now, fastDays) && now.getTime() - last < SLOW_INTERVAL_MIN * 60000) return false;
    var folder = stateFolder_(rootId);
    if (!folder) return false;
    var site = platformDoc_(rootId);
    if (!site) return false;
    props.setProperty('REVIEW_SYNC_AT', String(now.getTime()));

    var sig = reviewSignature_(folder);
    var stale = busy && now.getTime() - Number(props.getProperty('REVIEW_VIEW_AT') || 0) > REVIEW_VIEW_MIN * 60000;
    var send = sig !== props.getProperty('REVIEW_SIG') || stale;
    var answer = postReview_(site, send ? {view: siteView_(props)} : {});
    if (send) reviewSent_(props, sig, now);
    // 회원들이 골 판독을 마쳤으면 러너를 한 번 돌린다 — YouTube 구간 정보에 골을 적는다(judging.py)
    if (answer.judged) { props.setProperty('JUDGED_DUE', '1'); kick = true; } else props.deleteProperty('JUDGED_DUE');
    if (!answer.ops.length && !answer.needView) return kick;

    var done = answer.ops.map(function (op) {
      var result = doneBefore_(props, op.id);
      if (!result) {
        result = applyOp_(op);
        if (result.kick) kick = true;
        result = {id: op.id, ok: result.ok, text: result.text};
        rememberDone_(props, result);                     // 답을 못 전해도 다음에 같은 요청을 두 번 하지 않는다
      }
      return result;
    });
    sig = reviewSignature_(folder);
    postReview_(site, {view: siteView_(props), done: done});
    reviewSent_(props, sig, now);
  } catch (e) {
    console.warn('사이트와 검토 목록을 맞추지 못했습니다: ' + (e && e.message ? e.message : e));
  }
  return kick;
}

function postReview_(site, body) {
  var resp = UrlFetchApp.fetch(site.url + '/api/matches/review/sync', {
    method: 'post', contentType: 'application/json', headers: {'x-hl-key': site.key},
    payload: JSON.stringify(body), followRedirects: false, muteHttpExceptions: true
  });
  if (resp.getResponseCode() !== 200) throw new Error('HTTP ' + resp.getResponseCode());
  var out = JSON.parse(resp.getContentText());
  return {ops: Array.isArray(out.ops) ? out.ops.slice(0, 20) : [], needView: !!out.needView, judged: out.judged === true};
}

function reviewSent_(props, sig, now) {
  props.setProperty('REVIEW_SIG', sig);
  props.setProperty('REVIEW_VIEW_AT', String(now.getTime()));
}

/** 경기·클립·월간 파일이 바뀌었는지 한 줄로. 파일 내용을 읽지 않아 자주 불러도 가볍다. */
function reviewSignature_(folder) {
  var it = folder.getFiles(), rows = [];
  while (it.hasNext()) {
    var f = it.next(), name = f.getName();
    if (/^(games|clips|monthly)_.+\.json$/.test(name) && !f.isTrashed()) rows.push(name + ':' + f.getLastUpdated().getTime());
  }
  var h = 5381, text = rows.sort().join('|');
  for (var i = 0; i < text.length; i++) h = (h * 33 + text.charCodeAt(i)) % 4294967296;
  return rows.length + '-' + h;
}

/** 사이트에 보낼 목록: 손볼 경기와 최근 2주 경기, 그리고 월간. 손볼 경기가 있는지도 적어 둔다(다음 확인 간격). */
function siteView_(props) {
  var folder = stateFolder_(rootFolderId_());
  var list = listDays_();
  var recent = kstDate_(Date.now() - 14 * 86400000);
  var games = [], busy = false;
  list.days.forEach(function (day) {
    day.games.forEach(function (g) {
      if (UNPUBLISHED.indexOf(g.status) >= 0 || g.status === 'failed') busy = true;
      if ((g.attention || day.date >= recent) && games.length < 24) games.push({date: day.date, label: g.label});
    });
  });
  games = games.map(function (g) {
    var v = viewGame_(loadGame_(folder, g.date, g.label), readJson_(folder, clipsName_(g.date, g.label)));
    return {
      date: v.date, label: v.label, status: v.status, name: v.name, kind: v.kind, opponent: v.opponent,
      attackEnd: v.attackEnd, switchAtIdx: v.switchAtIdx, autoAt: v.autoAt, ytUrl: v.ytUrl, error: v.error,
      editable: v.editable, publishable: v.publishable, hasEnd: v.hasEnd,
      clips: v.clips.map(function (c) {
        return {idx: c.idx, fileId: c.fileId, dur: c.dur, peak: c.peak, shots: c.shots, end: c.end,
                sideOverride: c.sideOverride, removed: c.removed, conceded: c.conceded, source: c.source};
      })
    };
  });
  props.setProperty('REVIEW_BUSY', busy || list.months.some(function (m) { return MONTHLY_ACTIVE.indexOf(m.status) >= 0; }) ? '1' : '0');
  var view = {games: games, opponents: list.opponents, months: list.months.map(function (m) {
    return {month: m.month, status: m.status, games: m.games, untagged: m.untagged, ytUrl: m.ytUrl, canBuild: MONTHLY_ACTIVE.indexOf(m.status) < 0};
  })};
  var ids = [];
  games.forEach(function (g) { g.clips.forEach(function (c) { if (c.fileId) ids.push(c.fileId); }); });
  try {
    var map = thumbs_(ids);
    games.forEach(function (g) { g.clips.forEach(function (c) { if (map[c.fileId]) c.thumb = map[c.fileId]; }); });
  } catch (e) { /* 사진이 없어도 목록은 보낸다 */ }
  if (JSON.stringify(view).length > REVIEW_BODY_MAX) games.forEach(function (g) { g.clips.forEach(function (c) { delete c.thumb; }); });
  while (games.length > 1 && JSON.stringify(view).length > REVIEW_BODY_MAX) games.pop();       // 오래된 날짜부터 뺀다
  return view;
}

/** 요청 하나를 적용한다. {ok, text, kick}. 화면에 그대로 보일 짧은 말로 답한다. */
function applyOp_(op) {
  var saved = false, kick = false;
  try {
    if (op.type === 'month') {
      rebuildMonth_(op.month);
      return {ok: true, text: '월간 영상을 만들기 시작했습니다.', kick: true};
    }
    if (op.type !== 'game') throw new Error('모르는 요청입니다');
    checkKey_(op.date, op.label);
    if (op.fields && Object.keys(op.fields).length) {
      var set = setGame_(op.date, op.label, op.fields);
      kick = !!(set.retitle || set.kick);
      saved = true;
    }
    if (op.clips && Object.keys(op.clips).length) {
      tagClips_(op.date, op.label, op.clips, false);
      saved = true;
    }
    if (!op.publish) return {ok: true, text: '저장했습니다.', kick: kick};
    var out = publishGames_(op.date, [op.label]);
    if (out.started.length) return {ok: true, text: '게시를 시작했습니다.', kick: true};
    throw new Error(out.skipped[0].reason);
  } catch (e) {
    var why = String((e && e.message) || e);
    return {ok: false, text: (saved ? '표시는 저장했지만 게시하지 못했습니다: ' : '반영하지 못했습니다: ') + why, kick: kick};
  }
}

function doneList_(props) {
  try {
    var list = JSON.parse(props.getProperty('REVIEW_DONE') || '[]');
    return Array.isArray(list) ? list : [];
  } catch (e) {
    return [];
  }
}

function doneBefore_(props, id) {
  return doneList_(props).filter(function (d) { return d.id === id; })[0] || null;
}

function rememberDone_(props, result) {
  var list = doneList_(props);
  list.push({id: result.id, ok: result.ok, text: result.text.slice(0, 200)});
  props.setProperty('REVIEW_DONE', JSON.stringify(list.slice(-20)));
}
