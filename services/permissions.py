"""Serverski opis postojećih prava; ne zamenjuje provere poslovnih transakcija."""
import hashlib
import json

from ..authorization import transaction_actor
from ..db import run_transaction
from ..repositories import scope as scope_repo, projects as project_repo
from . import scope, projects


def context(connection, actor):
    admin = actor['role'] == 'admin'
    managed = scope.managed_departments(connection, actor)
    memberships = scope_repo.memberships(connection, actor['id'])
    visible, manageable = projects.permissions(connection, actor) if not admin else (set(), set())
    readable = scope.readable_user_ids(connection, actor) if not admin else set()
    manageable_users, candidates = set(), set()
    if actor['role'] == 'manager':
        rows = connection.execute('''SELECT u.id,u.role,u.is_active,
            count(ud.department_id)>0 AND bool_and(ud.department_id=ANY(%s::uuid[])) AS contained
            FROM users u LEFT JOIN user_departments ud ON ud.user_id=u.id
            GROUP BY u.id''', (list(managed),)).fetchall()
        manageable_users = {row['id'] for row in rows if row['contained'] and row['is_active']
                            and row['role']=='worker' and row['id']!=actor['id']}
        candidates = {row['id'] for row in rows if row['contained'] and row['is_active']
                      and row['role'] in ('admin','manager')}
    assigned = connection.execute('SELECT id,status,project_id FROM tasks WHERE assigned_to=%s ORDER BY id',
                                  (actor['id'],)).fetchall()
    work = connection.execute(project_repo.EFFECTIVE_CTE + '''SELECT p.id FROM projects p
        JOIN effective_participants ep ON ep.project_id=p.id WHERE ep.user_id=%s
        AND p.status='active' AND p.archived_at IS NULL ORDER BY p.id''', (actor['id'],)).fetchall()
    project_state = connection.execute('SELECT id,status,archived_at FROM projects WHERE id=ANY(%s::uuid[]) ORDER BY id',
                                       (list(visible),)).fetchall()
    result = {'user_id':str(actor['id']), 'role':actor['role'],
              'managed_department_ids': sorted(map(str, managed)),
              'visible_department_ids': sorted(map(str, memberships if actor['role']=='worker' else managed)),
              'manageable_user_ids': sorted(map(str, manageable_users)),
              'manageable_project_ids': sorted(map(str, manageable)),
              'visible_project_ids': sorted(map(str, visible)),
              'readable_log_user_ids': sorted(map(str, readable)),
              'manager_candidate_ids': sorted(map(str, candidates))}
    revision = {**result, 'memberships': sorted(map(str,memberships)), 'assigned':assigned,
                'work':work, 'project_state':project_state}
    raw = json.dumps(revision, sort_keys=True, default=str, separators=(',',':')).encode()
    result['revision'] = hashlib.sha256(raw).hexdigest()
    return result


def current():
    return run_transaction(lambda connection: context(connection, transaction_actor(connection)))
