"""Account-bound LIVE appeals traced in TikTok's official LIVE Center frontend.

History details use perception/violation/info and the unified reason form.
Snapshot restrictions use eco/appeal_detail, check_appeal, then appeal.
Reading details never submits an appeal. Mutations are single-attempt.
"""
from copy import deepcopy
from urllib.parse import parse_qs, urlencode, urlsplit

from Libs.live_management import LiveManagementError, _checked, _dict, _identifier


APPEAL_STATUSES = {
    0: '无法申诉', 1: '未申诉', 2: '审核中',
    3: '申诉通过', 4: '申诉未通过', 5: '直播已结束', 6: '处罚已过期',
    7: '已过申诉期限', 8: '关联直播封禁', 9: '申诉通过（限制仍保留）',
}
SNAPSHOT_STATUSES = {0: '未申诉', 1: '审核中', 2: '申诉未通过',
                     3: '处罚已调整', 4: '权限已恢复', 5: '申诉通过',
                     6: '新增限制', 7: '永久限制'}
APPEAL_REASONS = (
    ('我不理解此次处罚原因', 'pm_mt_rulesGuidance_feedback_sheet_understand_reason'),
    ('我认为此次限制属于误判', 'pm_mt_rulesGuidance_feedback_sheet_wrong_reason'),
    ('我认为自己未违反社区自律公约', 'pm_mt_rulesGuidance_feedback_sheet_cg_reason'),
    ('我认为此次处罚过重', 'pm_mt_rulesGuidance_feedback_sheet_harsh_reason'),
    ('其他原因', 'pm_mt_rulesGuidance_feedback_sheet_other_reason'),
)


def appeal_status(value):
    return APPEAL_STATUSES.get(value, '暂无状态') if type(value) is int else '暂无状态'


def record_id(record):
    punish = _dict(_dict(record).get('punish_info'))
    value = punish.get('punish_record_id_str') or punish.get('punish_record_id')
    return str(value) if value is not None else ''


def record_key(record):
    """Keep violation and punishment IDs distinct; either can identify a list row."""
    record = _dict(record)
    return (str(record.get('violation_id_str') or record.get('violation_id') or ''), record_id(record))


def _detail_link(value):
    """Unwrap official navigation without loading a URL or accepting arbitrary schemes."""
    query = {}
    for _ in range(4):
        if not isinstance(value, str) or len(value) > 16384 or any(ord(c) < 32 for c in value):
            return '', {}
        try:
            parts = urlsplit(value)
            params = parse_qs(parts.query, keep_blank_values=True)
            if any(len(v) != 1 for v in params.values()):
                return '', {}
            for key, values in params.items():
                if key != 'url':
                    if key in query and query[key] != values[0]:
                        return '', {}
                    query[key] = values[0]
            if parts.scheme in ('sslocal', 'aweme') and parts.netloc in (
                    'webview', 'webcast_webview', 'webcast_webview_popup', 'webcast_lynxview', 'webcast_lynxview_popup'):
                value = params.get('url', [''])[0]
                continue
            host = (parts.hostname or '').lower()
            if (parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443)
                    or not any(host == h or host.endswith('.' + h) for h in ('tiktok.com', 'tiktokv.com', 'tiktokcdn.com'))):
                return '', {}
            return value, query
        except ValueError:
            return '', {}
    return '', {}


def appeal_route(record):
    url, query = _detail_link(_dict(_dict(record).get('punish_info')).get('detail_url'))
    path = urlsplit(url).path if url else ''
    if query.get('snapshot_id') and ('ban_detail' in path or 'ban-detail' in path):
        snapshot = _identifier(query['snapshot_id'], 'Appeal snapshot ID')
        return {'kind': 'snapshot', 'id': snapshot, 'feature_type': query.get('feature_type', ''),
                'official_url': 'https://livecenter.tiktok.com/treco/ban_detail?' + urlencode(
                    {'snapshot_id': snapshot, 'feature_type': query.get('feature_type', '')})}
    # The public punish-detail UI fetches with record_id || punish_id.
    # Fall back to the list's explicit punishment record ID, never violation_id.
    generic_path = 'punish_detail' in path or 'punish-detail' in path
    identifier = (query.get('record_id') or query.get('punish_id')) if generic_path else record_id(record)
    if identifier:
        identifier = _identifier(identifier, 'Punishment record ID')
        return {'kind': 'general', 'id': identifier, 'official_url':
                'https://livecenter.tiktok.com/punish_detail?' + urlencode({'record_id': identifier})}
    return {'kind': 'external', 'id': '', 'official_url': url if url and not path.endswith('.js') else ''}


class LiveAppeals:
    def __init__(self, stream, record, *, priority_region='', expected_user_id='', is_current=lambda: True):
        self.stream = stream
        self.selected = deepcopy(record)
        self.priority_region = priority_region
        self.user_id = str(expected_user_id or '')
        self.is_current = is_current

    def _context(self):
        if not self.is_current():
            raise LiveManagementError('当前选中的账号已变更，请重新打开该违规记录。')
        if self.stream.client.kind != 'pc':
            raise LiveManagementError('直播违规申诉需要使用已保存的 PC 设备配置。')

    def _account(self):
        self._context()
        account = _dict(self.stream._cookie_account_info(self.priority_region))
        uid = _identifier(account.get('user_id_str') or account.get('user_id'), '已登录账号 ID')
        if self.user_id and uid != self.user_id:
            raise LiveManagementError('当前登录的账号已变更，请重新打开该违规记录。')
        self.user_id = uid

    def _request(self, endpoint, fields, *, post=False):
        self._context()
        profile = self.stream.client.record
        params = self.stream._studio_params(device_id=profile.get('device_id', ''),
            install_id=profile.get('install_id', ''), priority_region=self.priority_region)
        url = self.stream.getServerUrl().rstrip('/') + '/webcast/' + endpoint
        if post:
            response = self.stream._signed_post_json(url, params=params, payload=fields,
                priority_region=self.priority_region, timeout=20, retry=False)
        else:
            fields = {**fields, 'language': 'en'}
            params.update(fields)
            response = self.stream._signed_get_json(url, params=params,
                priority_region=self.priority_region, timeout=20)
        return _checked(response, '直播违规申诉')

    def _fresh_record(self):
        self._account()
        key = record_key(self.selected)
        if not any(key):
            raise ValueError('该违规记录缺少可用的标识符。')
        profile = self.stream.client.record
        errors = []
        for kind in (0, 1):
            try:
                result = self.stream.getEcoViolationList(device_id=profile.get('device_id', ''),
                    install_id=profile.get('install_id', ''), priority_region=self.priority_region, violation_list_type=kind)
            except Exception as exc:
                errors.append(str(exc))
                continue
            for record in result.get('records', []):
                if record_key(record) == key:
                    return deepcopy(record)
        raise LiveManagementError('无法在当前选中账号中验证该违规记录，请刷新“安全”页面重试。'
                                  + (' ' + errors[0] if errors else ''))

    def load(self):
        record = self._fresh_record()
        route = appeal_route(record)
        state = {'user_id': self.user_id, 'record': record, 'route': route, 'can_submit': False,
                 'reason': '此类限制请在 TikTok 官方详情页中查看与处理。'}
        if route['kind'] == 'snapshot':
            data = self._request('eco/appeal_detail/', {'snapshot_id': route['id'],
                'feature_type': route['feature_type'], 'version_code': 1}, post=True)
            if not isinstance(data, dict):
                raise LiveManagementError('TikTok 返回了无法识别的申诉详情数据。')
            detail_uid = data.get('user_id_str') or data.get('user_id')
            if not detail_uid or str(detail_uid) != self.user_id:
                raise LiveManagementError('该申诉详情不属于当前选中的账号。')
            allowed, reason = False, 'TikTok 暂未对此限制开放申诉入口。'
            if data.get('show_appeal_button') is True:
                check = self._request('eco/check_appeal/', {'snapshot_id': route['id']}, post=True)
                if not isinstance(check, dict):
                    raise LiveManagementError('TikTok 未确认该记录的申诉资格。')
                status = check.get('check_status')
                allowed = (type(status) is int and status == 1) if status else check.get('status') is True
                reason = '' if allowed else {
                    2: '存在关联的直播封禁，当前无法提交申诉。', 3: '该限制已提交过申诉。',
                    4: '该权限现已恢复，无需申诉。'}.get(status, 'TikTok 暂不允许对此记录提交申诉。')
            state.update(detail=data, can_submit=allowed,
                         status=(SNAPSHOT_STATUSES.get(data['status'], '状态不可用')
                                 if type(data.get('status')) is int else '状态不可用'), reason=reason)
        elif route['kind'] == 'general':
            listed_id = record_id(record)
            data = self._request('perception/violation/info/', {'punish_id': route['id']})
            if not isinstance(data, dict) or not isinstance(data.get('violation_record'), dict):
                raise LiveManagementError('TikTok 返回了无法识别的违规详情数据。')
            record = data['violation_record']
            original_violation, _ = record_key(self.selected)
            detail_violation, _ = record_key(record)
            submission_id = record_id(record)
            if (not submission_id or (listed_id and submission_id != listed_id) or
                    (not listed_id and (not original_violation or original_violation != detail_violation)) or
                    (original_violation and detail_violation and original_violation != detail_violation)):
                raise LiveManagementError('TikTok 返回了不匹配的违规记录，请刷新“安全”页面后重试。')
            # A detail URL can use an alias; the official form submits the
            # verified record ID returned by detail, not that lookup alias.
            route['submission_id'] = _identifier(submission_id, '处罚记录 ID')
            route['official_url'] = 'https://livecenter.tiktok.com/punish_detail?' + urlencode({'record_id': submission_id})
            detail, punish = _dict(data.get('detail')), _dict(record.get('punish_info'))
            status = punish.get('appeal_status')
            specialized = detail.get('punish_type_id', punish.get('punish_type_id')) in (45, 99)
            can_submit = type(status) is int and status == 1 and not specialized
            state.update(record=record, detail=detail, status=appeal_status(status), can_submit=can_submit,
                         reason=('该版权限制需通过 TikTok 官方举证表单提交申诉。' if specialized
                                 else '' if can_submit else 'TikTok 暂未对该违规开放新的申诉入口。'))
        else:
            state['status'] = appeal_status(_dict(record.get('punish_info')).get('appeal_status'))
        return state

    def submit(self, expected_route, reason_key='', explanation=''):
        state = self.load()  # Fresh account, membership, details and eligibility before any mutation.
        route = state['route']
        if route != expected_route:
            raise LiveManagementError('申诉路径已变化，请先刷新详情后再提交。')
        if not state['can_submit']:
            raise LiveManagementError(state['reason'] or '该限制无法再次申诉。')
        if route['kind'] == 'snapshot':
            endpoint, body = 'eco/appeal/', {'snapshot_id': route['id']}
        else:
            if reason_key not in {key for _, key in APPEAL_REASONS}:
                raise ValueError('请选择申诉原因。')
            if not isinstance(explanation, str):
                raise ValueError('申诉说明必须为文本。')
            explanation = explanation.strip()
            if len(explanation.encode('utf-16-le')) // 2 > 140:
                raise ValueError('申诉说明最多支持 140 个字符。')
            if reason_key == APPEAL_REASONS[-1][1]:
                if not explanation:
                    raise ValueError('选择“其他原因”时请填写申诉说明。')
            else:
                explanation = ''  # Official form exposes an explanation only for Other.
            endpoint, body = 'perception/appeal/', {'punish_id': route['submission_id'], 'text_evidence_title': reason_key,
                'text_evidence_desc': explanation, 'appeal_req_scene': 4, 'enter_from': 'rg_violation_list', 'language': 'en'}
        self._account()
        self._request(endpoint, body, post=True)
        result = {'user_id': self.user_id, 'submitted': True, 'state': state}
        try:
            result['state'] = self.load()
        except Exception as exc:
            result['refresh_warning'] = 'TikTok 已受理申诉，但刷新最新状态失败：' + str(exc)
        return result
