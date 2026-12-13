import re

from flask import Blueprint,jsonify,request

from ..auth import authenticated
from ..errors import APIError
from ..services import logs as service
from ..validation import integer,iso_date,json_body,query_boolean,text,timestamp,uuid4


blueprint = Blueprint('logs',__name__,url_prefix='/api/logs')
BIGINT_MAX = 9223372036854775807
SORT_FIELDS = ('user_name', 'project_name', 'task_name', 'start_time', 'end_time', 'spent_time', 'note')


def query_integer(value, field, *, minimum=0, maximum=BIGINT_MAX):
    if not re.fullmatch(r'[0-9]{1,19}', value):
        raise APIError('invalid_input', f'{field} must be a decimal integer')
    return integer(int(value), field, minimum=minimum, maximum=maximum)


def work_input(*, with_submission=False):
    fields = {'project_id','task_id','start_time','end_time','spent_time','note'}
    if with_submission:
        fields.add('submission_id')
    data = json_body(fields,
                     {'project_id','start_time','end_time','spent_time'})
    data['project_id'] = uuid4(data['project_id'],'project_id')
    if data.get('task_id') is not None:
        data['task_id'] = uuid4(data['task_id'], 'task_id')
    data['start_time'] = timestamp(data['start_time'],'start_time')
    data['end_time'] = timestamp(data['end_time'],'end_time')
    data['spent_time'] = integer(data['spent_time'],'spent_time',maximum=BIGINT_MAX)
    if 'note' in data and data['note'] is not None:
        data['note'] = text(data['note'],'note',minimum=0,maximum=1000,strip=False)
    if 'submission_id' in data:
        data['submission_id'] = uuid4(data['submission_id'],'submission_id')
    return data


@blueprint.post('')
@authenticated()
def create():
    return jsonify(service.create(work_input(with_submission=True))),201


@blueprint.post('/validate')
@authenticated()
def validate_work():
    service.validate_work(work_input())
    return '',204


@blueprint.post('/submissions/<submission_id>/resolve')
@authenticated()
def resolve_submission(submission_id):
    return jsonify(service.resolve_submission(uuid4(submission_id,'submission_id')))


@blueprint.get('')
@authenticated()
def list_logs():
    filters = {}
    for field in ('project_id','user_id','department_id','task_id'):
        if field in request.args:
            filters[field] = uuid4(request.args[field],field)
    for field in ('date_from','date_to'):
        if field in request.args:
            filters[field] = iso_date(request.args[field],field)
    for field in ('min_spent_time','max_spent_time'):
        value = request.args.get(field)
        if value is not None and value != '':
            filters[field] = query_integer(value, field)
    if 'min_spent_time' in filters and 'max_spent_time' in filters and filters['min_spent_time'] > filters['max_spent_time']:
        raise APIError('invalid_input','min_spent_time must not exceed max_spent_time')
    for field in ('has_task', 'has_note', 'all_time'):
        if field in request.args:
            filters[field] = query_boolean(request.args[field], field)
    if filters.get('has_task') is False and 'task_id' in filters:
        raise APIError('invalid_input', 'task_id conflicts with has_task=false')
    if filters.get('all_time') and ('date_from' in filters or 'date_to' in filters):
        raise APIError('invalid_input', 'all_time conflicts with date bounds')
    if not {'page', 'page_size', 'sort_by', 'sort_direction'}.intersection(request.args):
        return jsonify(service.list_logs(filters,request.args))
    if 'cursor' in request.args or 'limit' in request.args:
        raise APIError('invalid_input', 'Numbered pagination cannot be combined with cursor or limit')
    page = query_integer(request.args.get('page', '1'), 'page', minimum=1)
    page_size = query_integer(request.args.get('page_size', '50'), 'page_size')
    sort_by = request.args.get('sort_by', 'start_time')
    direction = request.args.get('sort_direction', 'desc')
    if page_size not in (25, 50, 100) or sort_by not in SORT_FIELDS or direction not in ('asc', 'desc'):
        raise APIError('invalid_input', 'Invalid page_size, sort_by or sort_direction')
    return jsonify(service.numbered_logs(filters, page, page_size, sort_by, direction))


@blueprint.get('/<log_id>')
@authenticated()
def detail(log_id):
    return jsonify(service.detail(uuid4(log_id)))


@blueprint.delete('/<log_id>')
@authenticated()
def delete(log_id):
    return jsonify(service.delete(uuid4(log_id)))
