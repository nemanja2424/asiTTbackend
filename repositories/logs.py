def create(connection, user_id, data):
    return connection.execute('''
        INSERT INTO logs(user_id,project_id,task_id,start_time,end_time,spent_time,note)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *
    ''', (user_id,data['project_id'],data.get('task_id'),data['start_time'],data['end_time'],data['spent_time'],data.get('note'))).fetchone()


def seal_submission(connection, user_id, submission_id):
    return connection.execute('''
        INSERT INTO log_submission_attempts(user_id,submission_id)
        VALUES (%s,%s) ON CONFLICT (user_id,submission_id) DO NOTHING
    ''', (user_id,submission_id)).rowcount == 1


def record_submission(connection, user_id, submission_id, log_id):
    connection.execute('''
        UPDATE log_submission_attempts SET log_id=%s
        WHERE user_id=%s AND submission_id=%s
    ''', (log_id,user_id,submission_id))


def submission_receipt(connection, user_id, submission_id):
    return connection.execute('''
        SELECT log_id FROM log_submission_attempts WHERE user_id=%s AND submission_id=%s
    ''', (user_id,submission_id)).fetchone()['log_id']


def overlaps(connection, user_id, start, end):
    return connection.execute('''
        SELECT EXISTS (SELECT 1 FROM logs WHERE user_id=%s
            AND tstzrange(start_time,end_time,'[)') && tstzrange(%s,%s,'[)')) AS overlaps
    ''', (user_id,start,end)).fetchone()['overlaps']


def find(connection, log_id, visible_users):
    clauses, params = ['id=%s'], [log_id]
    if visible_users is not None:
        clauses.append('user_id=ANY(%s::uuid[])')
        params.append(list(visible_users))
    return connection.execute(f"SELECT * FROM logs WHERE {' AND '.join(clauses)}",params).fetchone()


SORT_COLUMNS = {
    'user_name': 'lower(user_name)',
    'project_name': 'lower(project_name)',
    'task_name': 'lower(task_name)',
    'start_time': 'start_time',
    'end_time': 'end_time',
    'spent_time': 'spent_time',
    'note': 'lower(note)',
}
SORT_DIRECTIONS = {'asc': 'ASC', 'desc': 'DESC'}
# Unicode White_Space, nezavisno od kolacije baze.
NOTE_WHITESPACE = '\x09\x0a\x0b\x0c\x0d\x20\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000'


def log_predicate(visible_users, filters, lower, upper):
    clauses, params = [], []
    if visible_users is not None:
        clauses.append('l.user_id=ANY(%s::uuid[])')
        params.append(list(visible_users))
    for field in ('user_id','project_id','task_id'):
        if field in filters:
            clauses.append(f'l.{field}=%s')
            params.append(filters[field])
    if 'department_id' in filters:
        clauses.append('EXISTS (SELECT 1 FROM user_departments ud WHERE ud.user_id=l.user_id AND ud.department_id=%s)')
        params.append(filters['department_id'])
    if 'has_task' in filters:
        clauses.append('l.task_id IS NOT NULL' if filters['has_task'] else 'l.task_id IS NULL')
    if 'has_note' in filters:
        clauses.append("(btrim(coalesce(l.note, ''), %s) <> '') = %s")
        params.extend((NOTE_WHITESPACE, filters['has_note']))
    for key, comparator in (('min_spent_time','>='),('max_spent_time','<=')):
        if key in filters:
            clauses.append(f'l.spent_time {comparator} %s')
            params.append(filters[key])
    if lower is not None:
        clauses.append('l.start_time >= %s')
        params.append(lower)
    if upper is not None:
        clauses.append('l.start_time < %s')
        params.append(upper)
    return ' AND '.join(clauses) or 'TRUE', params


def list_logs(connection, visible_users, filters, lower, upper, after, limit):
    where, params = log_predicate(visible_users, filters, lower, upper)
    if after is not None:
        where += ' AND l.id > %s'
        params.append(after)
    params.append(limit+1)
    return connection.execute(f'SELECT l.* FROM logs l WHERE {where} ORDER BY l.id LIMIT %s',params).fetchall()


def numbered_logs(connection, users, filters, lower, upper, visible_projects, own_tasks,
                  page, page_size, sort_by, direction):
    where, params = log_predicate(users, filters, lower, upper)
    filtered = f'WITH filtered AS (SELECT l.* FROM logs l WHERE {where})'
    # Zbir i strana čitaju isti skup unutar postojeće SERIALIZABLE transakcije.
    totals = connection.execute(filtered + '''
        SELECT count(*) AS total_count, count(DISTINCT user_id) AS unique_users,
               coalesce(sum(spent_time), 0)::text AS total_spent_time
        FROM filtered
    ''', params).fetchone()
    total_pages = (totals['total_count'] + page_size - 1) // page_size
    page = min(page, max(1, total_pages))
    offset = (page - 1) * page_size
    items = []
    if total_pages:
        admin = visible_projects is None
        project_ids = [] if admin else list(visible_projects)
        column, order = SORT_COLUMNS[sort_by], SORT_DIRECTIONS[direction]
        order_by = f'{column} {order} NULLS LAST, id ASC'
        if sort_by in ('start_time', 'end_time', 'spent_time', 'note'):
            # Kada redosled zavisi samo od loga, nazive dohvati samo za traženu stranu.
            source = f'(SELECT * FROM filtered ORDER BY {order_by} LIMIT %s OFFSET %s)'
            source_params, page_params, page_clause = [page_size, offset], [], ''
        else:
            source = 'filtered'
            source_params, page_params, page_clause = [], [page_size, offset], 'LIMIT %s OFFSET %s'
        items = connection.execute(filtered + f'''
            , named AS (
                SELECT f.*, u.full_name AS user_name, p.name AS project_name, t.title AS task_name
                FROM {source} f
                LEFT JOIN users u ON u.id=f.user_id AND (%s OR u.is_active)
                LEFT JOIN projects p ON p.id=f.project_id AND (%s OR p.id=ANY(%s::uuid[]))
                LEFT JOIN tasks t ON t.id=f.task_id AND (p.id IS NOT NULL OR t.assigned_to=%s::uuid)
            )
            SELECT * FROM named ORDER BY {order_by} {page_clause}
        ''', [*params, *source_params, admin, admin, project_ids, own_tasks, *page_params]).fetchall()
    return {
        'items': items, **totals,
        'pagination': {
            'page': page, 'page_size': page_size, 'total_pages': total_pages,
            'has_previous': page > 1, 'has_next': page < total_pages,
        },
    }


def delete(connection,log_id):
    connection.execute('DELETE FROM logs WHERE id=%s',(log_id,))
