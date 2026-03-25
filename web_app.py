from __future__ import annotations

import json
import os
import secrets
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List

from flask import Flask, flash, jsonify, redirect, render_template, request, send_file, session, url_for

from database import BASE_DIR
from services import InventoryService


APP_TITLE = 'sistema.calcados.michelle'
SECRET_FILE = BASE_DIR / 'data' / 'web_secret.key'
ENV_FILE = BASE_DIR / 'env.local'
service = InventoryService()


VIEW_META = {
    'executive': {'label': 'Visão Geral', 'icon': '◉'},
    'stock': {'label': 'Estoque', 'icon': '▣'},
    'production': {'label': 'Produção', 'icon': '▲'},
    'integration': {'label': 'UpSeller / Saída', 'icon': '⇄'},
    'reports': {'label': 'Relatórios', 'icon': '◫'},
    'ai': {'label': 'iTeligence Michelle', 'icon': '✦'},
}


def _load_env_file(file_path: Path) -> None:
    if not file_path.exists():
        return
    try:
        for line in file_path.read_text(encoding='utf-8').splitlines():
            row = str(line or '').strip()
            if not row or row.startswith('#') or '=' not in row:
                continue
            key, value = row.split('=', 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_env_file(ENV_FILE)


def _resolve_secret_key() -> str:
    env_secret = str(os.getenv('WEB_SECRET_KEY', '')).strip()
    if env_secret:
        return env_secret
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    if SECRET_FILE.exists():
        try:
            value = SECRET_FILE.read_text(encoding='utf-8').strip()
            if value:
                return value
        except OSError:
            pass
    generated = secrets.token_urlsafe(48)
    try:
        SECRET_FILE.write_text(generated, encoding='utf-8')
    except OSError:
        return generated
    return generated


app = Flask(__name__, template_folder='templates', static_folder='static')
app.config['SECRET_KEY'] = _resolve_secret_key()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.config['APP_TITLE'] = APP_TITLE


@app.template_filter('number_br')
def number_br(value: Any) -> str:
    try:
        return f"{int(value or 0):,}".replace(',', '.')
    except Exception:
        return '0'


@app.template_filter('datetime_br')
def datetime_br(value: Any) -> str:
    raw = str(value or '').strip()
    if not raw:
        return '-'
    date_part = raw[:10]
    time_part = raw[11:16] if len(raw) >= 16 else ''
    parts = date_part.split('-')
    if len(parts) == 3:
        date_part = f'{parts[2]}/{parts[1]}/{parts[0]}'
    return f'{date_part} {time_part}'.strip()


@app.template_filter('priority_label')
def priority_label(value: Any) -> str:
    mapping = {
        'critical': 'Crítico',
        'high': 'Alta',
        'medium': 'Média',
        'low': 'Baixa',
        'positive': 'Positivo',
        'ok': 'OK',
    }
    return mapping.get(str(value or '').strip().lower(), str(value or '-').strip() or '-')


@app.template_filter('severity_class')
def severity_class(value: Any) -> str:
    raw = str(value or '').strip().lower()
    aliases = {
        'negative': 'critical',
        'alta': 'high',
        'média': 'medium',
        'media': 'medium',
        'baixa': 'low',
    }
    return aliases.get(raw, raw or 'medium')


@app.context_processor
def inject_globals() -> Dict[str, Any]:
    return {
        'app_title': APP_TITLE,
        'view_meta': VIEW_META,
        'current_user': get_current_user(),
        'admin_mode': bool(session.get('admin_mode')),
    }


def get_current_user() -> Dict[str, Any] | None:
    payload = session.get('user')
    if isinstance(payload, dict) and payload.get('username'):
        return payload
    return None



def is_admin_mode() -> bool:
    return bool(session.get('admin_mode'))



def allowed_views(user: Dict[str, Any] | None = None, admin_override: bool | None = None) -> List[str]:
    user = user or get_current_user()
    if not user:
        return []
    if admin_override is None:
        admin_override = is_admin_mode()
    if admin_override or str(user.get('role') or '').strip().lower() == 'admin':
        return list(VIEW_META.keys())
    module = str(user.get('module') or 'stock').strip().lower()
    base = ['executive', 'reports', 'ai']
    if module == 'production':
        return base[:1] + ['production', 'reports', 'ai']
    if module == 'integration':
        return base[:1] + ['integration', 'reports', 'ai']
    return ['executive', 'stock', 'reports', 'ai']



def build_redirect(view: str | None = None) -> str:
    if view:
        return url_for('dashboard', view=view)
    return url_for('dashboard')



def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not get_current_user():
            return redirect(url_for('login', next=request.path))
        return func(*args, **kwargs)

    return wrapper



def _parse_headers(raw: str) -> Dict[str, str]:
    text = str(raw or '').strip()
    if not text:
        return {}
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError('Os headers precisam estar em formato JSON objeto.')
    return {str(key): str(value) for key, value in payload.items()}



def _build_finishes_payload() -> Dict[str, List[Dict[str, str]]]:
    data = {}
    for color, items in service.color_finish_map().items():
        rows = []
        for item in items or []:
            rows.append({'value': str(item.get('value') or ''), 'label': str(item.get('label') or color)})
        if not rows:
            rows = [{'value': '', 'label': color}]
        data[str(color)] = rows
    return data



def _selection_payload() -> Dict[str, Any]:
    return {
        'reference': str(request.values.get('reference') or '').strip().upper(),
        'base_color': str(request.values.get('base_color') or '').strip(),
        'finish': str(request.values.get('finish') or '').strip(),
    }



def _stock_context() -> Dict[str, Any]:
    selection = _selection_payload()
    overview = service.get_stock_overview(
        selection['reference'],
        selection['base_color'],
        selection['finish'],
    )
    snapshot = None
    if selection['reference'] and selection['base_color']:
        snapshot = service.get_variant_snapshot(selection['reference'], selection['base_color'], selection['finish'])
    return {
        'selection': selection,
        'references': service.get_reference_options(),
        'base_colors': service.get_base_color_options(),
        'finish_map': _build_finishes_payload(),
        'overview': overview,
        'snapshot': snapshot,
        'alerts': service.get_stock_alerts(limit=18),
        'metrics': service.get_dashboard_metrics(),
    }



def _production_context() -> Dict[str, Any]:
    return {
        'references': service.get_reference_options(),
        'base_colors': service.get_base_color_options(),
        'finish_map': _build_finishes_payload(),
        'sizes': service.allowed_sizes(),
        'full_sheet_defaults': service.get_full_sheet_defaults(),
        'recent_production': service.list_recent_production(limit=80, grouped=True),
        'deleted_entries': service.list_deleted_production_entries(limit=30) if is_admin_mode() else [],
        'metrics': service.get_dashboard_metrics(),
    }



def _integration_context() -> Dict[str, Any]:
    return {
        'sync_config': service.get_sync_config(),
        'connection': service.get_connection_summary(),
        'sync_jobs': service.list_sync_jobs(limit=80),
        'external_sales': service.list_external_sales(limit=120),
        'integration_logs': service.list_integration_logs(limit=120),
        'status': service.get_last_sync_summary(),
    }



def _reports_context() -> Dict[str, Any]:
    report_type = str(request.args.get('report_type') or 'all').strip().lower()
    if report_type not in {'production', 'sales', 'all'}:
        report_type = 'all'
    start_date = str(request.args.get('start_date') or service.db.today_iso()).strip()
    end_date = str(request.args.get('end_date') or start_date).strip()
    charts = service.get_report_charts(report_type=report_type, start_date=start_date, end_date=end_date)
    return {
        'report_type': report_type,
        'start_date': start_date,
        'end_date': end_date,
        'charts': charts,
        'rows': charts.get('dataset', {}).get('rows', []),
        'summary': charts.get('dataset', {}).get('summary', {}),
    }



def _ai_context() -> Dict[str, Any]:
    dashboard = service.get_ai_dashboard(limit=8)
    history = service.db.list_ai_chat_messages(limit=24)
    return {
        'runtime': service.get_ai_runtime_status(),
        'dashboard': dashboard,
        'tasks': service.list_internal_tasks(),
        'chat_history': history[-16:],
        'selection': _selection_payload(),
        'references': service.get_reference_options(),
        'base_colors': service.get_base_color_options(),
        'finish_map': _build_finishes_payload(),
    }



def _executive_context() -> Dict[str, Any]:
    return {
        'dashboard': service.get_executive_dashboard(days=7),
    }


@app.get('/')
def home():
    if get_current_user():
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = str(request.form.get('username') or '').strip()
        password = str(request.form.get('password') or '').strip()
        user = service.authenticate(username, password)
        if not user:
            flash('Usuário ou senha inválidos.', 'error')
            return render_template('login.html', username=username)
        session.clear()
        session['user'] = user
        session['admin_mode'] = False
        flash(f"Bem-vindo, {user.get('display_name') or user.get('username')}.", 'success')
        return redirect(url_for('dashboard'))
    return render_template('login.html', username='')


@app.post('/logout')
@login_required
def logout():
    session.clear()
    flash('Sessão encerrada com sucesso.', 'info')
    return redirect(url_for('login'))


@app.post('/admin-mode')
@login_required
def enable_admin_mode():
    password = str(request.form.get('admin_password') or '').strip()
    if not password:
        flash('Digite a senha do modo Carvalho.', 'error')
        return redirect(build_redirect(request.form.get('return_view') or 'executive'))
    if service.verify_admin_password(password):
        session['admin_mode'] = True
        flash('Modo Carvalho ativado.', 'success')
    else:
        flash('Senha do modo Carvalho inválida.', 'error')
    return redirect(build_redirect(request.form.get('return_view') or 'executive'))


@app.post('/admin-mode/disable')
@login_required
def disable_admin_mode():
    session['admin_mode'] = False
    flash('Modo Carvalho desativado.', 'info')
    return redirect(build_redirect(request.form.get('return_view') or 'executive'))


@app.get('/app')
@login_required
def dashboard():
    user = get_current_user()
    allowed = allowed_views(user)
    requested_view = str(request.args.get('view') or '').strip().lower()
    current_view = requested_view if requested_view in allowed else (allowed[0] if allowed else 'executive')

    context = {
        'nav_views': allowed,
        'current_view': current_view,
        'user': user,
    }
    if current_view == 'stock':
        context.update(_stock_context())
    elif current_view == 'production':
        context.update(_production_context())
    elif current_view == 'integration':
        context.update(_integration_context())
    elif current_view == 'reports':
        context.update(_reports_context())
    elif current_view == 'ai':
        context.update(_ai_context())
    else:
        context.update(_executive_context())
    return render_template('dashboard.html', **context)


@app.post('/actions/production/register')
@login_required
def production_register():
    try:
        reference = str(request.form.get('reference') or '').strip().upper()
        base_color = str(request.form.get('base_color') or '').strip()
        finish = str(request.form.get('finish') or '').strip()
        is_full_sheet = str(request.form.get('is_full_sheet') or '').strip().lower() in {'1', 'true', 'on', 'yes'}
        size_quantities = {}
        if is_full_sheet:
            size_quantities = service.get_full_sheet_defaults()
        else:
            for size in service.allowed_sizes():
                size_quantities[size] = int(request.form.get(f'size_{size}') or 0)
        result = service.register_production(
            reference,
            base_color,
            finish,
            size_quantities,
            created_by=str(get_current_user().get('username') or 'web'),
            is_full_sheet=is_full_sheet,
        )
        total_pairs = int(result.get('total_pairs') or 0)
        flash(f'Produção registrada com sucesso: {total_pairs} par(es).', 'success')
    except Exception as exc:
        flash(f'Falha ao registrar produção: {exc}', 'error')
    return redirect(build_redirect('production'))


@app.post('/actions/production/delete')
@login_required
def production_delete():
    if not is_admin_mode():
        flash('A remoção de produção exige modo Carvalho.', 'error')
        return redirect(build_redirect('production'))
    try:
        movement_id = int(request.form.get('movement_id') or 0)
        result = service.reverse_production_entry(
            movement_id,
            reversed_by=str(get_current_user().get('username') or 'web'),
            extra_note='Removido pela interface web',
        )
        flash(f"Lançamento movido para a lixeira: {result.get('total_pairs', 0)} par(es).", 'success')
    except Exception as exc:
        flash(f'Falha ao remover produção: {exc}', 'error')
    return redirect(build_redirect('production'))


@app.post('/actions/production/restore')
@login_required
def production_restore():
    if not is_admin_mode():
        flash('A restauração de produção exige modo Carvalho.', 'error')
        return redirect(build_redirect('production'))
    try:
        batch_uid = str(request.form.get('batch_uid') or '').strip()
        movement_id_raw = str(request.form.get('movement_id') or '').strip()
        movement_id = int(movement_id_raw) if movement_id_raw else None
        result = service.restore_deleted_production_entry(
            movement_id=movement_id,
            batch_uid=batch_uid,
            restored_by=str(get_current_user().get('username') or 'web'),
        )
        flash(f"Lançamento restaurado: {result.get('total_pairs', 0)} par(es).", 'success')
    except Exception as exc:
        flash(f'Falha ao restaurar produção: {exc}', 'error')
    return redirect(build_redirect('production'))


@app.post('/actions/production/purge')
@login_required
def production_purge():
    if not is_admin_mode():
        flash('A limpeza da lixeira exige modo Carvalho.', 'error')
        return redirect(build_redirect('production'))
    try:
        batch_uid = str(request.form.get('batch_uid') or '').strip()
        purge_all = str(request.form.get('purge_all') or '').strip().lower() in {'1', 'true', 'on', 'yes'}
        service.purge_deleted_production_trash(
            batch_uid=batch_uid,
            purged_by=str(get_current_user().get('username') or 'web'),
            purge_all=purge_all,
        )
        flash('Lixeira administrativa limpa com sucesso.', 'success')
    except Exception as exc:
        flash(f'Falha ao limpar lixeira: {exc}', 'error')
    return redirect(build_redirect('production'))


@app.post('/actions/integration/save')
@login_required
def integration_save():
    try:
        payload = {
            'enabled': bool(request.form.get('enabled')),
            'watch_folder': str(request.form.get('watch_folder') or '').strip(),
            'source_url': str(request.form.get('source_url') or '').strip(),
            'source_url_enabled': bool(request.form.get('source_url_enabled')),
            'scan_interval_seconds': int(request.form.get('scan_interval_seconds') or 20),
            'auth_bearer_token': str(request.form.get('auth_bearer_token') or '').strip(),
            'auth_cookie': str(request.form.get('auth_cookie') or '').strip(),
            'xlsx_sheet_name': str(request.form.get('xlsx_sheet_name') or '').strip(),
            'request_headers': _parse_headers(request.form.get('request_headers') or ''),
        }
        service.save_sync_config(payload)
        flash('Configuração da integração salva com sucesso.', 'success')
    except Exception as exc:
        flash(f'Falha ao salvar integração: {exc}', 'error')
    return redirect(build_redirect('integration'))


@app.post('/actions/integration/test')
@login_required
def integration_test():
    try:
        result = service.test_sync_connection()
        category = 'success' if result.get('connected') else 'info'
        flash(str(result.get('message') or 'Teste de conexão concluído.'), category)
    except Exception as exc:
        flash(f'Falha ao testar conexão: {exc}', 'error')
    return redirect(build_redirect('integration'))


@app.post('/actions/integration/sync')
@login_required
def integration_sync():
    try:
        result = service.scan_upseller_now(created_by=str(get_current_user().get('username') or 'web'), force=True)
        flash(str(result.get('message') or 'Sincronização concluída.'), 'success')
    except Exception as exc:
        flash(f'Falha ao sincronizar UpSeller: {exc}', 'error')
    return redirect(build_redirect('integration'))


@app.get('/reports/pdf')
@login_required
def reports_pdf():
    try:
        report_type = str(request.args.get('report_type') or 'all').strip().lower()
        start_date = str(request.args.get('start_date') or service.db.today_iso()).strip()
        end_date = str(request.args.get('end_date') or start_date).strip()
        file_path = service.build_report_pdf(report_type=report_type, start_date=start_date, end_date=end_date)
        return send_file(file_path, as_attachment=True)
    except Exception as exc:
        flash(f'Falha ao gerar PDF: {exc}', 'error')
        return redirect(build_redirect('reports'))


@app.post('/actions/ai/run')
@login_required
def ai_run():
    try:
        result = service.run_ai_cycle(trigger='web_panel', send_notifications=False)
        level = 'success' if result.get('status') == 'success' else 'info'
        flash(str(result.get('message') or 'Ciclo da IA executado.'), level)
    except Exception as exc:
        flash(f'Falha ao executar IA: {exc}', 'error')
    return redirect(build_redirect('ai'))


@app.post('/actions/notifications/test')
@login_required
def notifications_test():
    try:
        result = service.test_notification_channels()
        flash(str(result.get('message') or 'Teste de notificação concluído.'), 'info')
    except Exception as exc:
        flash(f'Falha ao testar notificações: {exc}', 'error')
    return redirect(build_redirect('ai'))


@app.post('/actions/tasks/add')
@login_required
def task_add():
    try:
        title = str(request.form.get('title') or '').strip()
        priority = str(request.form.get('priority') or 'medium').strip().lower()
        service.add_internal_task(title, priority)
        flash('Tarefa adicionada com sucesso.', 'success')
    except Exception as exc:
        flash(f'Falha ao adicionar tarefa: {exc}', 'error')
    return redirect(build_redirect('ai'))


@app.post('/actions/tasks/toggle')
@login_required
def task_toggle():
    try:
        task_id = str(request.form.get('task_id') or '').strip()
        done = str(request.form.get('done') or '').strip().lower() in {'1', 'true', 'on', 'yes'}
        service.toggle_internal_task(task_id, done=done)
        flash('Tarefa atualizada.', 'success')
    except Exception as exc:
        flash(f'Falha ao atualizar tarefa: {exc}', 'error')
    return redirect(build_redirect('ai'))


@app.post('/actions/tasks/delete')
@login_required
def task_delete():
    try:
        task_id = str(request.form.get('task_id') or '').strip()
        service.delete_internal_task(task_id)
        flash('Tarefa removida.', 'info')
    except Exception as exc:
        flash(f'Falha ao remover tarefa: {exc}', 'error')
    return redirect(build_redirect('ai'))


@app.post('/api/chat')
@login_required
def api_chat():
    payload = request.get_json(silent=True) or {}
    question = str(payload.get('question') or '').strip()
    context = {
        'selection': {
            'reference': str(payload.get('reference') or '').strip().upper(),
            'base_color': str(payload.get('base_color') or '').strip(),
            'finish': str(payload.get('finish') or '').strip(),
        }
    }
    try:
        result = service.ask_michelle(question, context=context)
        return jsonify(result)
    except Exception as exc:
        return jsonify({'status': 'error', 'answer': str(exc)}), 500


@app.get('/health')
def health():
    return jsonify({'status': 'ok', 'app': APP_TITLE})


if __name__ == '__main__':
    host = str(os.getenv('HOST', '0.0.0.0')).strip() or '0.0.0.0'
    port = int(os.getenv('PORT', '5000'))
    app.run(host=host, port=port, debug=False, threaded=True)
