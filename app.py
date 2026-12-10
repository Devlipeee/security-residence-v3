"""Security Residence V3: páginas, validação e integração dos módulos locais."""
import csv
import hashlib
import io
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation,ROUND_HALF_UP
from functools import wraps

import click
import numpy as np
from authlib.integrations.flask_client import OAuth, OAuthError
from authlib.jose.errors import JoseError
from flask import Flask,abort,flash,g,jsonify,redirect,render_template,request,Response,session,url_for
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash,generate_password_hash
from database import close_db,get_db,init_db
from access import (BAHIA,authorize,eligible_areas,is_admin,local_to_utc,now_utc,policy_allows,require_person,save_grants)
from recognition import FaceEngine,FaceInputError,FaceSetupError,MODEL_ID,identify,rank_candidates


def login_required(admin=False, roles=None):
    def decorator(view):
        @wraps(view)
        def wrapped(*args,**kwargs):
            if g.user is None:
                if request.path.startswith('/api/'): abort(401)
                return redirect(url_for('login'))
            if admin and not is_admin(g.user): abort(403)
            if roles is not None and g.user['kind'] not in roles: abort(403)
            return view(*args,**kwargs)
        return wrapped
    return decorator


def text_field(key,maximum=120,required=True):
    value=request.form.get(key,'').strip()
    if (required and not value) or len(value)>maximum:
        raise ValueError(f'Confira o campo {key}: limite de {maximum} caracteres.')
    return value


def valid_email(value):
    value=value.strip().lower()
    if len(value)>180 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',value):
        raise ValueError('Informe um e-mail completo e sem espaços.')
    return value


def valid_password(password,confirmation):
    if not 10<=len(password)<=128: raise ValueError('Use uma senha de 10 a 128 caracteres.')
    if password!=confirmation: raise ValueError('A confirmação da senha está diferente.')
    return generate_password_hash(password)


def listed_unit(db,value):
    row=db.execute('SELECT id FROM units WHERE id=? AND listed=1',(value,)).fetchone()
    if not row: raise ValueError('Selecione uma casa da lista.')
    return row['id']


def create_app(test_config=None):
    app=Flask(__name__,instance_relative_config=True)
    Path(app.instance_path).mkdir(parents=True,exist_ok=True)
    if test_config is None:
        path=Path(app.instance_path)/'secret.key'
        try:
            with path.open('x',encoding='utf-8') as file: file.write(secrets.token_hex(32))
            os.chmod(path,0o600)
        except FileExistsError: pass
        secret=path.read_text(encoding='utf-8').strip()
    else: secret='test-only-secret'
    app.config.from_mapping(
        SECRET_KEY=secret,
        DATABASE=os.getenv(
            'SR_DATABASE',
            str(Path(app.instance_path)/'residence.sqlite3')
        ),
        CATALOG=str(Path(__file__).with_name('condominio.json')),
        MAX_CONTENT_LENGTH=3*1024*1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=os.getenv('SR_SESSION_COOKIE_SECURE','').lower() in ('1','true','yes'),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
        FACE_THRESHOLD=float(os.getenv('SR_FACE_THRESHOLD','0.50')),
        FACE_MARGIN=float(os.getenv('SR_FACE_MARGIN','0.08')),
        GOOGLE_CLIENT_ID=os.getenv('SR_GOOGLE_CLIENT_ID',''),
        GOOGLE_CLIENT_SECRET=os.getenv('SR_GOOGLE_CLIENT_SECRET',''),
        GOOGLE_REDIRECT_URI=os.getenv('SR_GOOGLE_REDIRECT_URI',''),
        APPLE_CLIENT_ID=os.getenv('SR_APPLE_CLIENT_ID',''),
        APPLE_CLIENT_SECRET=os.getenv('SR_APPLE_CLIENT_SECRET',''),
        APPLE_REDIRECT_URI=os.getenv('SR_APPLE_REDIRECT_URI',''),
    )
    if test_config: app.config.update(test_config)
    Path(app.config['DATABASE']).parent.mkdir(parents=True,exist_ok=True)
    if not 0<app.config['FACE_THRESHOLD']<=1 or not 0<=app.config['FACE_MARGIN']<1:
        raise ValueError('Parâmetros SFace inválidos. Remova valores antigos de LBPH: limiar deve estar entre 0 e 1.')
    oauth=OAuth(app)
    oauth_clients={}
    for provider,metadata_url,scope in (
        ('google','https://accounts.google.com/.well-known/openid-configuration','openid email profile'),
        ('apple','https://appleid.apple.com/.well-known/openid-configuration','openid email'),
    ):
        prefix=provider.upper()
        client_id=app.config[f'{prefix}_CLIENT_ID']
        client_secret=app.config[f'{prefix}_CLIENT_SECRET']
        if bool(client_id)!=bool(client_secret):
            raise ValueError(f'Configure ID e segredo do cliente OAuth {provider} juntos.')
        if client_id:
            oauth_clients[provider]=oauth.register(
                name=provider,
                client_id=client_id,
                client_secret=client_secret,
                server_metadata_url=metadata_url,
                client_kwargs={'scope':scope},
            )
    app.extensions['sr_oauth_providers']=oauth_clients
    if 'apple' in oauth_clients:
        if not app.config['SESSION_COOKIE_SECURE']:
            raise ValueError('OAuth Apple exige SR_SESSION_COOKIE_SECURE=1 e HTTPS.')
        app.config['SESSION_COOKIE_SAMESITE']='None'
    app.extensions['face_engine']=FaceEngine()
    app.extensions['face_write_lock']=threading.Lock()
    app.teardown_appcontext(close_db)
    if not app.testing:
        handler=RotatingFileHandler(Path(app.instance_path)/'diagnostico.log',maxBytes=1_000_000,backupCount=2,encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        app.logger.addHandler(handler)
    with app.app_context(): init_db()

    @app.before_request
    def protect_request():
        g.user=None
        if session.get('uid'):
            person=get_db().execute('SELECT * FROM people WHERE id=?',(session['uid'],)).fetchone()
            if person and person['active'] and person['approval']=='aprovada' and person['auth_version']==session.get('version') and person['password_hash']:
                g.user=person
            else: session.clear()
        session.setdefault('csrf',secrets.token_hex(32))
        apple_callback=(
            request.endpoint=='oauth_callback'
            and request.view_args
            and request.view_args.get('provider')=='apple'
            and 'apple' in oauth_clients
        )
        if request.method=='POST' and not apple_callback:
            token=request.headers.get('X-CSRF-Token') or request.form.get('csrf','')
            if not secrets.compare_digest(token,session['csrf']): abort(400,description='Página expirada. Atualize e tente novamente.')

    @app.after_request
    def headers(response):
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
            'Referrer-Policy':'same-origin','Permissions-Policy':'camera=(self), microphone=()',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"})
        return response

    @app.context_processor
    def context():
        unit_count=get_db().execute('SELECT COUNT(*) FROM units WHERE listed=1').fetchone()[0]
        return {
            'is_admin':is_admin,
            'is_independent_home':unit_count==1,
            'oauth_providers':tuple(oauth_clients),
            'kinds':{'morador':'Morador da casa','visitante':'Visitante','prestador':'Prestador'}
        }

    def establish_login(person):
        session.clear()
        session.update(
            uid=person['id'],
            version=person['auth_version'],
            csrf=secrets.token_hex(32),
        )
        session.permanent=True

    @app.template_filter('localtime')
    def localtime(value):
        return datetime.strptime(value,'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).astimezone(BAHIA).strftime('%d/%m/%Y %H:%M') if value else '—'

    @app.template_filter('inputtime')
    def inputtime(value):
        return datetime.strptime(value,'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).astimezone(BAHIA).strftime('%Y-%m-%dT%H:%M') if value else ''

    @app.template_filter('brl')
    def brl(value):
        amount = Decimal(int(value or 0)) / 100
        return 'R$ ' + f'{amount:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')

    @app.errorhandler(Exception)
    def error_page(error):
        if isinstance(error,HTTPException):
            code=error.code
            message={401:'Entre novamente para continuar.',403:'Esta ação não está disponível para seu perfil.',404:'Cadastro ou página não encontrado.',413:'Foto muito grande. Use a captura da página.'}.get(code,error.description)
        else:
            reference=secrets.token_hex(4);code=500
            app.logger.exception('Falha ref=%s',reference)
            message=f'Operação não concluída. Código {reference}. O administrador pode consultar o diagnóstico.'
        if request.path.startswith('/api/'): return jsonify(error=message),code
        return render_template('error.html',title='Não foi possível continuar',message=message),code

    @app.get('/')
    def landing():
        if g.user: return redirect(url_for('dashboard'))
        return render_template('welcome.html',title='Sua casa. Seus acessos.',units=get_db().execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall())

    @app.get('/health')
    def health():
        return jsonify(status='ok',application='security-residence-v3')

    @app.route('/register',methods=['GET','POST'])
    def register():
        if request.method=='GET': return redirect(url_for('landing'))
        db=get_db()
        try:
            name=text_field('nome');email=valid_email(request.form.get('email',''));phone=text_field('telefone',30,False)
            unit=listed_unit(db,request.form.get('unidade'))
            password_hash=valid_password(request.form.get('password',''),request.form.get('confirmation',''))
            if request.form.get('notice')!='1': raise ValueError('Confirme a leitura do aviso de cadastro.')
            # Public form never decides role, activation, ownership or privileges.
            with db:
                db.execute("INSERT INTO people(name,identifier,kind,unit_id,email,password_hash,phone,active,approval) VALUES (?,?,'morador',?,?,?,?,0,'pendente')",
                           (name,'MOR-'+secrets.token_hex(6).upper(),unit,email,password_hash,phone))
            flash('Cadastro recebido. A administração precisa confirmar seu vínculo com a casa antes do primeiro acesso.','success')
            return redirect(url_for('login'))
        except (ValueError,sqlite3.IntegrityError) as exc:
            flash(str(exc) if isinstance(exc,ValueError) else 'Já existe uma conta com este e-mail. Tente entrar ou procure a administração.','error')
        return render_template('welcome.html',title='Criar conta',units=db.execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall()),400

    @app.route('/login',methods=['GET','POST'])
    def login():
        if g.user: return redirect(url_for('dashboard'))
        if request.method=='POST':
            email=request.form.get('email','').strip().lower()[:180]
            db=get_db();instant=time.time()
            keys=[hashlib.sha256(('ip:'+str(request.remote_addr)).encode()).hexdigest(),hashlib.sha256(('account:'+email).encode()).hexdigest()]
            attempts=[db.execute('SELECT * FROM login_attempts WHERE key=?',(key,)).fetchone() for key in keys]
            if any(a and a['failures']>=8 and instant-a['last_at']<300 for a in attempts):
                flash('Muitas tentativas. Aguarde cinco minutos.','error')
                return render_template('login.html',title='Acessar conta'),429
            person=db.execute('SELECT * FROM people WHERE email=?',(email,)).fetchone()
            valid=person and person['password_hash'] and check_password_hash(person['password_hash'],request.form.get('password','')[:256])
            if valid and person['approval']!='aprovada':
                flash('Seu cadastro está aguardando análise ou não foi aprovado. Procure a administração.','error')
                return render_template('login.html',title='Acessar conta'),403
            if valid and person['active'] and person['kind'] in ('administrador','supervisor','porteiro','morador'):
                with db:
                    for key in keys: db.execute('DELETE FROM login_attempts WHERE key=?',(key,))
                establish_login(person)
                return redirect(url_for('dashboard'))
            with db:
                for key,attempt in zip(keys,attempts):
                    count=attempt['failures']+1 if attempt and instant-attempt['last_at']<300 else 1
                    db.execute('INSERT OR REPLACE INTO login_attempts VALUES (?,?,?)',(key,count,instant))
                db.execute('DELETE FROM login_attempts WHERE last_at<?',(instant-86400,))
            flash('E-mail ou senha incorretos, ou conta desativada.','error')
        return render_template('login.html',title='Acessar conta')

    @app.get('/auth/<provider>')
    def oauth_login(provider):
        client=oauth_clients.get(provider)
        if not client: abort(404)
        redirect_uri=app.config.get(f'{provider.upper()}_REDIRECT_URI') or url_for(
            'oauth_callback',provider=provider,_external=True
        )
        options={'nonce':secrets.token_urlsafe(32)}
        if provider=='apple':
            options['response_mode']='form_post'
        return client.authorize_redirect(redirect_uri,**options)

    @app.route('/auth/<provider>/callback',methods=['GET','POST'])
    def oauth_callback(provider):
        client=oauth_clients.get(provider)
        if not client: abort(404)
        if (provider=='apple' and request.method!='POST') or (
            provider=='google' and request.method!='GET'
        ):
            abort(405)
        try:
            token=client.authorize_access_token()
        except (OAuthError,JoseError) as exc:
            app.logger.warning(
                'OAuth callback rejected provider=%s error_type=%s',
                provider,type(exc).__name__
            )
            flash('Não foi possível concluir a autenticação externa. Tente novamente.','error')
            return redirect(url_for('login'))

        claims=token.get('userinfo')
        email=claims.get('email') if claims else None
        verified=claims.get('email_verified') if claims else None
        if not isinstance(email,str) or not (
            verified is True or isinstance(verified,str) and verified.lower()=='true'
        ):
            flash('O provedor não confirmou um e-mail verificado. Use o acesso por senha.','error')
            return redirect(url_for('login'))
        try:
            email=valid_email(email)
        except ValueError:
            flash('O provedor não retornou um e-mail válido. Use o acesso por senha.','error')
            return redirect(url_for('login'))

        person=get_db().execute(
            "SELECT * FROM people WHERE email=? AND kind IN "
            "('administrador','supervisor','porteiro','morador') "
            "AND active=1 AND approval='aprovada' AND password_hash IS NOT NULL",
            (email,)
        ).fetchone()
        if not person:
            flash('Não há uma conta ativa aprovada vinculada a esse e-mail. Use o acesso por senha ou procure a administração.','error')
            return redirect(url_for('login'))
        establish_login(person)
        return redirect(url_for('dashboard'))

    @app.post('/logout')
    def logout(): session.clear();return redirect(url_for('login'))

    @app.get('/dashboard')
    @login_required()
    def dashboard():
        db=get_db();kind=g.user['kind'];admin=is_admin(g.user)
        supervisor=kind=='supervisor';porter=kind=='porteiro'
        package_alerts=[]
        if admin or supervisor:
            counts={'pessoas':db.execute("SELECT COUNT(*) FROM people WHERE active=1 AND kind NOT IN ('administrador','supervisor','porteiro')").fetchone()[0],
                    'liberados':db.execute('SELECT COUNT(*) FROM access_events WHERE allowed=1').fetchone()[0],
                    'negados':db.execute('SELECT COUNT(*) FROM access_events WHERE allowed=0').fetchone()[0],
                    'encomendas':db.execute("SELECT COUNT(*) FROM packages WHERE status='aguardando'").fetchone()[0]}
            if admin:
                counts['pendentes']=db.execute("SELECT COUNT(*) FROM people WHERE approval='pendente'").fetchone()[0]
            events=db.execute('SELECT e.*,p.name person,a.name area FROM access_events e LEFT JOIN people p ON p.id=e.person_id JOIN areas a ON a.id=e.area_id ORDER BY e.id DESC LIMIT 5').fetchall()
        elif porter:
            counts={'encomendas':db.execute("SELECT COUNT(*) FROM packages WHERE status='aguardando'").fetchone()[0]}
            events=db.execute(
                'SELECT e.*,p.name person,a.name area FROM access_events e '
                'LEFT JOIN people p ON p.id=e.person_id JOIN areas a ON a.id=e.area_id '
                'WHERE e.operator_id=? ORDER BY e.id DESC LIMIT 5',
                (g.user['id'],)
            ).fetchall()
        else:
            counts={'pessoas':db.execute('SELECT COUNT(*) FROM people WHERE owner_id=? AND active=1',(g.user['id'],)).fetchone()[0],
                    'liberacoes':db.execute('SELECT COUNT(DISTINCT x.person_id) FROM permissions x JOIN people p ON p.id=x.person_id WHERE p.owner_id=? AND p.active=1 AND x.starts_at<=? AND x.ends_at>?',(g.user['id'],now_utc(),now_utc())).fetchone()[0],
                    'encomendas':db.execute("SELECT COUNT(*) FROM packages WHERE status='aguardando' AND (unit_id=? OR resident_id=?)",(g.user['unit_id'],g.user['id'])).fetchone()[0]}
            events=[]
            package_alerts=db.execute(
                "SELECT pk.package_type,pk.created_at received_at,pk.carrier,u.name unit "
                "FROM packages pk JOIN units u ON u.id=pk.unit_id "
                "WHERE pk.status='aguardando' AND (pk.unit_id=? OR pk.resident_id=?) "
                "ORDER BY pk.id DESC LIMIT 5",
                (g.user['unit_id'],g.user['id'])
            ).fetchall()
        unit=db.execute('SELECT name FROM units WHERE id=?',(g.user['unit_id'],)).fetchone()
        return render_template('dashboard.html',title='Visão geral' if admin else 'Minha casa',
                               counts=counts,events=events,unit=unit,package_alerts=package_alerts)

    @app.route('/account',methods=['GET','POST'])
    @login_required()
    def account():
        db=get_db()
        if request.method=='POST':
            try:
                if not check_password_hash(g.user['password_hash'],request.form.get('current','')):
                    raise ValueError('Informe sua senha atual para confirmar as alterações.')
                if request.form.get('action')=='password':
                    hashed=valid_password(request.form.get('password',''),request.form.get('confirmation',''))
                    db.execute('UPDATE people SET password_hash=?,auth_version=auth_version+1 WHERE id=?',(hashed,g.user['id']))
                else:
                    name=text_field('nome');email=valid_email(request.form.get('email',''));phone=text_field('telefone',30,False)
                    db.execute('UPDATE people SET name=?,email=?,phone=?,auth_version=auth_version+1 WHERE id=?',(name,email,phone,g.user['id']))
                db.commit();session.clear();flash('Alterações salvas. Entre novamente com seus dados atualizados.','success')
                return redirect(url_for('login'))
            except (ValueError,sqlite3.IntegrityError) as exc:
                db.rollback();flash(str(exc) if isinstance(exc,ValueError) else 'Este e-mail já pertence a outra conta.','error')
        return render_template('account.html',title='Meus dados',unit=db.execute('SELECT name FROM units WHERE id=?',(g.user['unit_id'],)).fetchone())

    @app.get('/people')
    @login_required(roles=('administrador','supervisor','morador'))
    def people():
        db=get_db();q=request.args.get('q','').strip()[:100]
        sql="SELECT p.*,u.name unit,o.name owner,f.person_id has_face FROM people p LEFT JOIN units u ON u.id=p.unit_id LEFT JOIN people o ON o.id=p.owner_id LEFT JOIN face_profiles f ON f.person_id=p.id WHERE p.kind NOT IN ('administrador','supervisor','porteiro') AND (p.name LIKE ? OR p.identifier LIKE ?)"
        params=['%'+q+'%','%'+q+'%']
        if g.user['kind']=='morador': sql+=' AND p.owner_id=? AND p.unit_id=?';params += [g.user['id'],g.user['unit_id']]
        rows=db.execute(sql+' ORDER BY p.name',params).fetchall()
        title='Pessoas' if is_admin(g.user) or g.user['kind']=='supervisor' else 'Pessoas da minha casa'
        return render_template('people.html',title=title,people=rows,q=q)

    @app.route('/people/new',methods=['GET','POST'])
    @app.route('/people/<int:person_id>/edit',methods=['GET','POST'])
    @login_required(roles=('administrador','supervisor','morador'))
    def edit_person(person_id=None):
        db=get_db();admin=is_admin(g.user)
        supervisor=g.user['kind']=='supervisor'
        if supervisor:
            if person_id is None: abort(403)
            person=db.execute(
                "SELECT * FROM people WHERE id=? AND kind IN ('morador','visitante','prestador') "
                "AND password_hash IS NULL",
                (person_id,)
            ).fetchone()
            if not person: abort(404)
            if request.method=='POST':
                try:
                    name=text_field('nome')
                    phone=text_field('telefone',30,False)
                    with db:
                        db.execute(
                            'UPDATE people SET name=?,phone=? WHERE id=?',
                            (name,phone,person_id)
                        )
                    app.logger.info(
                        'Common person updated person_id=%s actor_id=%s',
                        person_id,g.user['id']
                    )
                    flash('Dados da pessoa atualizados.','success')
                    return redirect(url_for('people'))
                except ValueError as exc:
                    flash(str(exc),'error')
            return render_template(
                'person_form.html',title='Editar pessoa',person=person,
                primary=False,supervisor=True,owners=[],units=[]
            )

        person=require_person(db,g.user,person_id) if person_id else None
        if person and person['kind'] in ('supervisor','porteiro'):
            abort(404)
        primary=bool(person and person['password_hash'])
        if request.method=='POST':
            try:
                name=text_field('nome');phone=text_field('telefone',30,False)
                if primary:
                    kind=person['kind'];owner_id=None
                    unit_id=listed_unit(db,request.form.get('unidade')) if kind!='administrador' else None
                    email=valid_email(request.form.get('email',''))
                else:
                    kind=request.form.get('perfil')
                    if kind not in ('morador','visitante','prestador'): raise ValueError('Selecione um perfil válido.')
                    owner_id=request.form.get('owner_id') if admin else g.user['id']
                    owner=db.execute("SELECT * FROM people WHERE id=? AND kind='morador' AND active=1 AND approval='aprovada' AND password_hash IS NOT NULL AND owner_id IS NULL",(owner_id,)).fetchone()
                    if not owner: raise ValueError('Escolha o morador responsável pela casa. O cadastro dele precisa estar aprovado.')
                    owner_id=owner['id'];unit_id=listed_unit(db,owner['unit_id']);email=None
                with db:
                    if person:
                        db.execute('UPDATE people SET name=?,phone=?,kind=?,unit_id=?,owner_id=?,email=?,auth_version=auth_version+1 WHERE id=?',(name,phone,kind,unit_id,owner_id,email,person_id))
                        if not primary and (person['owner_id']!=owner_id or person['kind']!=kind): db.execute('DELETE FROM permissions WHERE person_id=?',(person_id,))
                    else:
                        person_id=db.execute('INSERT INTO people(name,identifier,kind,unit_id,owner_id,phone) VALUES (?,?,?,?,?,?)',(name,'PES-'+secrets.token_hex(6).upper(),kind,unit_id,owner_id,phone)).lastrowid
                flash('Cadastro salvo. Cadastre uma foto e defina a liberação.','success')
                return redirect(url_for('people'))
            except (ValueError,sqlite3.IntegrityError) as exc:
                db.rollback();flash(str(exc) if isinstance(exc,ValueError) else 'E-mail já cadastrado ou dados incompatíveis.','error')
        owners=db.execute("SELECT p.id,p.name,u.name unit FROM people p JOIN units u ON u.id=p.unit_id WHERE p.kind='morador' AND p.active=1 AND p.approval='aprovada' AND p.password_hash IS NOT NULL AND p.owner_id IS NULL ORDER BY p.name").fetchall() if admin else []
        return render_template('person_form.html',title='Editar pessoa' if person else 'Adicionar pessoa',person=person,primary=primary,supervisor=False,owners=owners,units=db.execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall())

    @app.post('/people/<int:person_id>/toggle')
    @login_required(roles=('administrador','morador'))
    def toggle_person(person_id):
        db=get_db();person=require_person(db,g.user,person_id)
        if person['kind']=='administrador' or person['approval']!='aprovada': abort(403)
        with db: db.execute('UPDATE people SET active=1-active,auth_version=auth_version+1 WHERE id=?',(person_id,))
        flash('Situação atualizada.','success');return redirect(url_for('people'))

    @app.route('/staff',methods=['GET','POST'])
    @login_required(admin=True)
    def staff():
        db=get_db()
        if request.method=='POST':
            try:
                name=text_field('nome')
                email=valid_email(request.form.get('email',''))
                kind=request.form.get('perfil')
                if kind not in ('supervisor','porteiro'):
                    raise ValueError('Selecione um perfil de equipe válido.')
                password_hash=valid_password(
                    request.form.get('password',''),
                    request.form.get('confirmation','')
                )
                with db:
                    person_id=db.execute(
                        'INSERT INTO people(name,identifier,kind,email,password_hash,approval) '
                        'VALUES (?,?,?,?,?,\'aprovada\')',
                        (name,'STAFF-'+secrets.token_hex(6).upper(),kind,email,password_hash)
                    ).lastrowid
                app.logger.info(
                    'Staff account created person_id=%s actor_id=%s kind=%s',
                    person_id,g.user['id'],kind
                )
                flash('Conta da equipe criada. Informe a senha inicial ao usuário com segurança.','success')
                return redirect(url_for('staff'))
            except ValueError as exc:
                flash(str(exc),'error')
            except sqlite3.IntegrityError:
                db.rollback()
                flash('Este e-mail já pertence a uma conta.','error')
        accounts=db.execute(
            "SELECT id,name,email,kind,active,created_at FROM people "
            "WHERE kind IN ('supervisor','porteiro') ORDER BY kind,name"
        ).fetchall()
        return render_template(
            'staff.html',title='Equipe',accounts=accounts
        )

    @app.post('/staff/<int:person_id>/toggle')
    @login_required(admin=True)
    def toggle_staff(person_id):
        db=get_db()
        person=db.execute(
            "SELECT id,active,kind FROM people WHERE id=? AND kind IN ('supervisor','porteiro')",
            (person_id,)
        ).fetchone()
        if not person: abort(404)
        with db:
            db.execute(
                'UPDATE people SET active=1-active,auth_version=auth_version+1 WHERE id=?',
                (person_id,)
            )
        app.logger.info(
            'Staff account status changed person_id=%s actor_id=%s active=%s',
            person_id,g.user['id'],1-person['active']
        )
        flash('Situação da conta da equipe atualizada.','success')
        return redirect(url_for('staff'))

    @app.get('/requests')
    @login_required(admin=True)
    def requests_page():
        rows=get_db().execute("SELECT p.*,u.name unit FROM people p LEFT JOIN units u ON u.id=p.unit_id WHERE p.kind='morador' AND p.password_hash IS NOT NULL AND (p.reviewed_at IS NOT NULL OR p.approval='pendente') ORDER BY p.id DESC").fetchall()
        return render_template('requests.html',title='Solicitações de moradores',requests=rows)

    @app.post('/requests/<int:person_id>/review')
    @login_required(admin=True)
    def review_request(person_id):
        db=get_db()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                person=db.execute("SELECT * FROM people WHERE id=? AND approval='pendente' AND kind='morador' AND password_hash IS NOT NULL",(person_id,)).fetchone()
                if not person: raise ValueError('Solicitação já analisada ou não encontrada.')
                action=request.form.get('action')
                if action not in ('approve','reject'): abort(400)
                unit_id=listed_unit(db,request.form.get('unidade')) if action=='approve' else person['unit_id']
                db.execute('UPDATE people SET approval=?,active=?,unit_id=?,reviewed_by=?,reviewed_at=?,auth_version=auth_version+1 WHERE id=?',('aprovada' if action=='approve' else 'rejeitada',int(action=='approve'),unit_id,g.user['id'],now_utc(),person_id))
            flash('Solicitação analisada.','success')
        except ValueError as exc: flash(str(exc),'error')
        return redirect(url_for('requests_page'))

    @app.route('/permissions',methods=['GET','POST'])
    @login_required(roles=('administrador','morador'))
    def permissions():
        db=get_db()
        target=request.form.get('person_id',type=int) if request.method=='POST' else request.args.get('person_id',type=int)
        person=require_person(db,g.user,target) if target else None
        if request.method=='POST':
            if not person: abort(400)
            try:
                with db: save_grants(db,g.user,person,request.form)
                flash('Liberação salva. Ao vencer o horário, novas entradas serão negadas.','success')
                return redirect(url_for('permissions',person_id=person['id']))
            except ValueError as exc: flash(str(exc),'error')
        sql="SELECT p.*,u.name unit FROM people p LEFT JOIN units u ON u.id=p.unit_id WHERE p.password_hash IS NULL AND p.kind!='administrador'"
        params=[]
        if not is_admin(g.user): sql+=' AND p.owner_id=? AND p.unit_id=?';params=[g.user['id'],g.user['unit_id']]
        options=db.execute(sql+' ORDER BY p.name',params).fetchall()
        grants=db.execute('SELECT x.*,a.name area FROM permissions x JOIN areas a ON a.id=x.area_id WHERE x.person_id=?',(person['id'],)).fetchall() if person else []
        areas=eligible_areas(db,person['kind']) if person else []
        areas=[a for a in areas if policy_allows(db,'morador',a['id'])]
        return render_template('permissions.html',title='Liberações',person=person,people=options,grants=grants,areas=areas,selected={x['area_id'] for x in grants},current=datetime.now(BAHIA).strftime('%Y-%m-%dT%H:%M'))

    @app.post('/permissions/<int:person_id>/revoke')
    @login_required(roles=('administrador','morador'))
    def revoke_permissions(person_id):
        db=get_db();require_person(db,g.user,person_id)
        with db: db.execute('DELETE FROM permissions WHERE person_id=?',(person_id,))
        flash('Todas as liberações desta pessoa foram revogadas.','success');return redirect(url_for('permissions',person_id=person_id))

    @app.route('/settings',methods=['GET','POST'])
    @login_required(admin=True)
    def settings():
        db=get_db()
        if request.method=='POST':
            try:
                area_id=int(request.form.get('area_id',''))
                if not db.execute('SELECT 1 FROM areas WHERE id=? AND listed=1',(area_id,)).fetchone(): raise ValueError('Selecione uma área do catálogo.')
                allowed=request.form.getlist('perfis')
                if not set(allowed).issubset({'morador','visitante','prestador'}): raise ValueError('Perfil inválido.')
                with db:
                    db.execute('UPDATE areas SET active=? WHERE id=?',(int(request.form.get('active')=='1'),area_id))
                    for kind in ('morador','visitante','prestador'): db.execute('UPDATE area_policy SET enabled=? WHERE area_id=? AND kind=?',(int(kind in allowed),area_id,kind))
                flash('Regras da área atualizadas.','success')
            except ValueError as exc: flash(str(exc),'error')
        return render_template('settings.html',title='Condomínio',units=db.execute('SELECT * FROM units WHERE listed=1 ORDER BY name').fetchall(),areas=db.execute('SELECT * FROM areas WHERE listed=1 ORDER BY id').fetchall(),policies={(r['area_id'],r['kind']) for r in db.execute('SELECT * FROM area_policy WHERE enabled=1')})

    @app.get('/camera')
    @login_required(roles=('administrador','porteiro','morador'))
    def camera():
        person_id=request.args.get('person_id',type=int)
        person=require_person(get_db(),g.user,person_id,allow_self=True) if person_id else None
        if person and g.user['kind'] not in ('administrador','morador'): abort(403)
        if not person and g.user['kind'] not in ('administrador','porteiro'): abort(403)
        has_face=get_db().execute('SELECT 1 FROM face_profiles WHERE person_id=?',(person_id,)).fetchone() if person else None
        return render_template('camera.html',title='Cadastro facial' if person else 'Portaria',person=person,has_face=has_face,areas=get_db().execute('SELECT * FROM areas WHERE active=1 AND listed=1 ORDER BY id').fetchall())

    @app.get('/people/<int:person_id>/photo')
    @login_required(roles=('administrador','morador'))
    def photo(person_id):
        require_person(get_db(),g.user,person_id,allow_self=True)
        row=get_db().execute('SELECT image FROM face_profiles WHERE person_id=?',(person_id,)).fetchone()
        if not row: abort(404)
        return Response(row['image'],mimetype='image/png')

    @app.post('/api/faces/<int:person_id>')
    @login_required(roles=('administrador','morador'))
    def enroll_face(person_id):
        db=get_db();person=require_person(db,g.user,person_id,allow_self=True)
        if not person['active'] or person['approval']!='aprovada': return jsonify(error='Ative e aprove o cadastro antes de coletar a foto.'),400
        data=request.get_json(silent=True)
        if not isinstance(data,dict) or data.get('acknowledged') is not True: return jsonify(error='Confirme que informou a finalidade da coleta à pessoa.'),400
        try:
            image,embedding=app.extensions['face_engine'].prepare(data.get('frame'))
            with app.extensions['face_write_lock']:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    others=db.execute('SELECT person_id,embedding,model FROM face_profiles WHERE person_id!=?',(person_id,)).fetchall()
                    ranked=rank_candidates(np.frombuffer(embedding,dtype='<f4'),others)
                    if ranked and ranked[0][0]>=app.config['FACE_THRESHOLD']:
                        raise FaceInputError('Este rosto é semelhante a outro cadastro. Procure a administração para verificar a duplicidade.')
                    db.execute('INSERT INTO face_profiles VALUES (?,?,?,?,?,?,1) ON CONFLICT(person_id) DO UPDATE SET image=excluded.image,embedding=excluded.embedding,model=excluded.model,updated_at=excluded.updated_at,recorded_by=excluded.recorded_by,notice_acknowledged=1',
                        (person_id,image,embedding,MODEL_ID,now_utc(),g.user['id']))
            return jsonify(message='Foto validada e salva. Este cadastro possui uma única imagem.',photo_url=url_for('photo',person_id=person_id))
        except FaceInputError as exc: return jsonify(error=str(exc)),422
        except FaceSetupError as exc:
            app.logger.exception('Preparo facial indisponível');return jsonify(error=str(exc)),503
        except Exception:
            reference=secrets.token_hex(4);app.logger.exception('Cadastro facial ref=%s',reference)
            return jsonify(error=f'Não foi possível processar a foto. Código {reference}. Execute o diagnóstico e envie o relatório ao responsável.'),500

    @app.post('/people/<int:person_id>/faces/delete')
    @login_required(roles=('administrador','morador'))
    def delete_face(person_id):
        db=get_db();require_person(db,g.user,person_id,allow_self=True)
        with db: db.execute('DELETE FROM face_profiles WHERE person_id=?',(person_id,))
        flash('Foto e características faciais excluídas.','success');return redirect(url_for('camera',person_id=person_id))

    @app.post('/api/access')
    @login_required(roles=('administrador','porteiro'))
    def check_access():
        data=request.get_json(silent=True)
        if not isinstance(data,dict): abort(400)
        db=get_db()
        try: area_id=int(data.get('area_id'))
        except (ValueError,TypeError): return jsonify(error='Selecione uma área.'),400
        if not db.execute('SELECT 1 FROM areas WHERE id=? AND listed=1',(area_id,)).fetchone(): return jsonify(error='Selecione uma área do condomínio.'),400
        person_id,score,allowed=None,None,False
        try:
            _,embedding=app.extensions['face_engine'].prepare(data.get('frame'))
            rows=db.execute('SELECT person_id,embedding,model FROM face_profiles').fetchall()
            person_id,score,reason=identify(np.frombuffer(embedding,dtype='<f4'),rows,app.config['FACE_THRESHOLD'],app.config['FACE_MARGIN'])
            if person_id is not None: allowed,reason=authorize(db,person_id,area_id)
        except (FaceInputError,FaceSetupError) as exc:
            reason=str(exc)
            if isinstance(exc,FaceSetupError): app.logger.exception('Portaria indisponível')
        except Exception:
            reference=secrets.token_hex(4);app.logger.exception('Portaria ref=%s',reference)
            reason=f'Falha técnica {reference}; consulte o diagnóstico'
        with db:
            db.execute('INSERT INTO access_events(person_id,area_id,operator_id,allowed,reason,similarity,algorithm) VALUES (?,?,?,?,?,?,?)',(person_id,area_id,g.user['id'],int(allowed),reason,score,MODEL_ID))
        row=db.execute('SELECT name FROM people WHERE id=?',(person_id,)).fetchone()
        return jsonify(allowed=bool(allowed),person=row['name'] if row else None,reason=reason,message='Acesso autorizado' if allowed else 'Acesso negado')

    def event_rows(limit,offset=0):
        clauses=[];params=[]
        if request.args.get('outcome') in ('0','1'): clauses.append('e.allowed=?');params.append(request.args['outcome'])
        area=request.args.get('area_id',type=int)
        if area: clauses.append('e.area_id=?');params.append(area)
        sql='SELECT e.*,p.name person,a.name area FROM access_events e LEFT JOIN people p ON p.id=e.person_id JOIN areas a ON a.id=e.area_id'
        if clauses: sql+=' WHERE '+' AND '.join(clauses)
        return get_db().execute(sql+' ORDER BY e.id DESC LIMIT ? OFFSET ?',params+[limit,offset]).fetchall()

    @app.get('/history')
    @login_required(roles=('administrador','supervisor'))
    def history():
        page=min(100000,max(1,request.args.get('page',1,type=int) or 1));rows=event_rows(51,(page-1)*50)
        return render_template('history.html',title='Histórico de acessos',events=rows[:50],more=len(rows)>50,page=page,areas=get_db().execute('SELECT * FROM areas ORDER BY name').fetchall())

    @app.get('/history.csv')
    @login_required(roles=('administrador','supervisor'))
    def export_history():
        output=io.StringIO();writer=csv.writer(output,delimiter=';')
        keys=['id','created_at','person','area','allowed','reason','similarity','algorithm','distance']
        writer.writerow(['Evento','Data UTC','Pessoa','Área','Autorizado','Motivo','Similaridade SFace','Modelo','Distância antiga LBPH'])
        for row in event_rows(10000):
            values=[]
            for key in keys:
                value='' if row[key] is None else str(row[key]);values.append("'"+value if value.startswith(('=','+','-','@','\r','\t')) else value)
            writer.writerow(values)
        return Response('\ufeff'+output.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=historico.csv'})

    def parse_money(value):
        text=str(value or '').strip().replace('R$','').replace(' ','')
        if not text:
            raise ValueError('Informe um valor.')
        if ',' in text:
            text=text.replace('.','').replace(',','.')
        try:
            amount=Decimal(text).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
        except InvalidOperation as exc:
            raise ValueError('Informe um valor monetário válido.') from exc
        if not amount.is_finite() or amount<0 or amount>Decimal('999999999.99'):
            raise ValueError('O valor deve estar entre R$ 0,00 e R$ 999.999.999,99.')
        return int(amount*100)

    def valid_expense_month(value):
        if not re.fullmatch(r'\d{4}-\d{2}',value or ''):
            raise ValueError('Selecione um mês válido.')
        try:
            datetime.strptime(value,'%Y-%m')
        except ValueError as exc:
            raise ValueError('Selecione um mês válido.') from exc
        return value

    def expense_summary(db,month):
        rows=db.execute(
            'SELECT category,SUM(amount_cents) total FROM expenses '
            'WHERE substr(expense_date,1,7)=? GROUP BY category ORDER BY total DESC',
            (month,)
        ).fetchall()
        budgets=db.execute('SELECT category,amount_cents FROM budgets WHERE month=?',(month,)).fetchall()
        budget_map={row['category']:row['amount_cents'] for row in budgets}
        total=sum(row['total'] for row in rows)
        budget_total=sum(budget_map.values())
        max_total=max([row['total'] for row in rows]+[1])
        categories=[
            {'name':row['category'],'total':row['total'],'budget':budget_map.get(row['category'],0),
             'pct':round(row['total']*100/max_total)}
            for row in rows
        ]
        return total,budget_total,categories

    @app.route('/packages',methods=['GET','POST'])
    @login_required(roles=('administrador','supervisor','porteiro','morador'))
    def packages_page():
        db=get_db()
        admin=is_admin(g.user)
        supervisor=g.user['kind']=='supervisor'
        porter=g.user['kind']=='porteiro'
        can_operate=admin or porter
        if request.method=='POST':
            if not can_operate:
                abort(403)
            try:
                unit_id=int(request.form.get('unit_id',''))
                if not db.execute('SELECT 1 FROM units WHERE id=? AND listed=1',(unit_id,)).fetchone():
                    raise ValueError('Selecione uma unidade disponível no catálogo.')
                carrier=text_field('carrier',100,False)
                package_type=text_field('package_type',60,False) or 'Encomenda'
                note=text_field('note',300,False)
                with db:
                    db.execute(
                        'INSERT INTO packages(unit_id,carrier,package_type,note,received_by) VALUES (?,?,?,?,?)',
                        (unit_id,carrier,package_type,note,g.user['id'])
                    )
                flash('Encomenda registrada para a unidade.','success')
                return redirect(url_for('packages_page'))
            except (ValueError,sqlite3.IntegrityError) as exc:
                db.rollback()
                flash(str(exc) if isinstance(exc,ValueError) else 'Não foi possível registrar a encomenda.','error')

        if admin or supervisor or porter:
            rows=db.execute(
                'SELECT pk.*,u.name unit,p.name resident FROM packages pk '
                'JOIN units u ON u.id=pk.unit_id LEFT JOIN people p ON p.id=pk.resident_id '
                'ORDER BY CASE pk.status WHEN \'aguardando\' THEN 0 ELSE 1 END,pk.id DESC LIMIT 200'
            ).fetchall()
            units=db.execute('SELECT id,name FROM units WHERE listed=1 ORDER BY name').fetchall() if can_operate else []
            residents_by_unit={}
            residents=db.execute(
                "SELECT id,name,unit_id FROM people WHERE kind='morador' AND active=1 "
                "AND approval='aprovada' AND unit_id IS NOT NULL ORDER BY name"
            ).fetchall() if porter else []
            if admin:
                residents=db.execute(
                    "SELECT id,name,unit_id FROM people WHERE kind='morador' AND active=1 "
                    "AND approval='aprovada' AND unit_id IS NOT NULL ORDER BY name"
                ).fetchall()
            for resident in residents:
                residents_by_unit.setdefault(resident['unit_id'],[]).append(resident)
        else:
            rows=db.execute(
                'SELECT pk.*,u.name unit,p.name resident FROM packages pk '
                'JOIN units u ON u.id=pk.unit_id LEFT JOIN people p ON p.id=pk.resident_id '
                'WHERE pk.unit_id=? OR pk.resident_id=? '
                'ORDER BY CASE pk.status WHEN \'aguardando\' THEN 0 ELSE 1 END,pk.id DESC LIMIT 200',
                (g.user['unit_id'],g.user['id'])
            ).fetchall()
            units,residents_by_unit=[],{}
        return render_template(
            'packages.html',title='Encomendas',packages=rows,units=units,
            residents_by_unit=residents_by_unit,admin=admin,porter=porter,
            can_operate=can_operate
        )

    @app.post('/packages/<int:package_id>/deliver')
    @login_required(roles=('administrador','porteiro'))
    def deliver_package(package_id):
        db=get_db()
        package=db.execute(
            "SELECT * FROM packages WHERE id=? AND status='aguardando'",(package_id,)
        ).fetchone()
        if not package:
            abort(404)
        resident_id=request.form.get('resident_id',type=int)
        resident=None
        if resident_id:
            resident=db.execute(
                "SELECT id,name FROM people WHERE id=? AND unit_id=? AND kind='morador' "
                "AND active=1 AND approval='aprovada'",
                (resident_id,package['unit_id'])
            ).fetchone()
        if not resident:
            flash('Selecione um morador ativo da unidade para registrar a retirada.','error')
        else:
            with db:
                db.execute(
                    "UPDATE packages SET status='entregue',delivered_at=?,delivered_to=?,delivered_by=? "
                    "WHERE id=? AND status='aguardando'",
                    (now_utc(),resident['name'],g.user['id'],package_id)
                )
            flash('Retirada registrada.','success')
        return redirect(url_for('packages_page'))

    @app.route('/finances',methods=['GET','POST'])
    @login_required(roles=('administrador','supervisor'))
    def finances():
        db=get_db()
        current_month=datetime.now(BAHIA).strftime('%Y-%m')
        try:
            month=valid_expense_month(request.values.get('month',current_month)[:7])
        except ValueError:
            month=current_month
        simulation=None
        if request.method=='POST':
            action=request.form.get('action','')
            try:
                if action=='expense':
                    date=text_field('date',10)
                    datetime.strptime(date,'%Y-%m-%d')
                    category=text_field('category',60)
                    description=text_field('description',160)
                    supplier=text_field('supplier',120,False)
                    cents=parse_money(request.form.get('amount'))
                    with db:
                        db.execute(
                            'INSERT INTO expenses(expense_date,category,description,supplier,amount_cents,created_by) '
                            'VALUES (?,?,?,?,?,?)',
                            (date,category,description,supplier,cents,g.user['id'])
                        )
                    flash('Despesa registrada.','success')
                    return redirect(url_for('finances',month=date[:7]))
                if action=='budget':
                    category=text_field('category',60)
                    cents=parse_money(request.form.get('amount'))
                    with db:
                        db.execute(
                            'INSERT INTO budgets(month,category,amount_cents,created_by) VALUES (?,?,?,?) '
                            'ON CONFLICT(month,category) DO UPDATE SET amount_cents=excluded.amount_cents,'
                            'created_by=excluded.created_by',
                            (month,category,cents,g.user['id'])
                        )
                    flash('Orçamento atualizado.','success')
                    return redirect(url_for('finances',month=month))
                if action=='import':
                    upload=request.files.get('file')
                    if not upload or not upload.filename.lower().endswith('.csv'):
                        raise ValueError('Selecione um arquivo CSV.')
                    raw=upload.read(2*1024*1024+1)
                    if len(raw)>2*1024*1024:
                        raise ValueError('O CSV deve ter no máximo 2 MB.')
                    text=raw.decode('utf-8-sig')
                    try:
                        dialect=csv.Sniffer().sniff(text[:4096],delimiters=';,')
                    except csv.Error:
                        dialect=csv.excel
                        dialect.delimiter=';'
                    reader=csv.DictReader(io.StringIO(text),dialect=dialect)
                    headers={str(header).strip().lower():header for header in (reader.fieldnames or [])}
                    columns={
                        'date':headers.get('data'),
                        'category':headers.get('categoria'),
                        'description':headers.get('descrição') or headers.get('descricao'),
                        'supplier':headers.get('fornecedor'),
                        'amount':headers.get('valor')
                    }
                    if not all(columns[key] for key in ('date','category','description','amount')):
                        raise ValueError('O CSV precisa de Data, Categoria, Descrição, Fornecedor (opcional) e Valor.')
                    inserted=skipped=0
                    with db:
                        for line_number,row in enumerate(reader,start=2):
                            if line_number>2002:
                                raise ValueError('O CSV pode conter no máximo 2.000 despesas.')
                            date=str(row.get(columns['date'],'')).strip()
                            try:
                                if '/' in date:
                                    date=datetime.strptime(date,'%d/%m/%Y').strftime('%Y-%m-%d')
                                else:
                                    datetime.strptime(date,'%Y-%m-%d')
                            except ValueError as exc:
                                raise ValueError(f'Data inválida na linha {line_number}.') from exc
                            category=str(row.get(columns['category'],'')).strip()
                            description=str(row.get(columns['description'],'')).strip()
                            supplier=str(row.get(columns['supplier'],'')).strip() if columns['supplier'] else ''
                            if not category or len(category)>60 or not description or len(description)>160 or len(supplier)>120:
                                raise ValueError(f'Confira categoria, descrição e fornecedor na linha {line_number}.')
                            cents=parse_money(row.get(columns['amount']))
                            import_key=hashlib.sha256(
                                f'{date}|{category.casefold()}|{description.casefold()}|{supplier.casefold()}|{cents}'.encode()
                            ).hexdigest()
                            cursor=db.execute(
                                'INSERT OR IGNORE INTO expenses(expense_date,category,description,supplier,amount_cents,'
                                'source,import_key,created_by) VALUES (?,?,?,?,?,\'csv\',?,?)',
                                (date,category,description,supplier,cents,import_key,g.user['id'])
                            )
                            if cursor.rowcount:
                                inserted+=1
                            else:
                                skipped+=1
                    flash(f'Importação concluída: {inserted} incluída(s), {skipped} duplicada(s) ignorada(s).','success')
                    return redirect(url_for('finances',month=month))
                if action=='simulate':
                    category=text_field('category',60)
                    percent=Decimal(request.form.get('percent','0').replace(',','.'))
                    if not percent.is_finite() or not Decimal('0')<percent<=Decimal('100'):
                        raise ValueError('Informe uma redução entre 0 e 100%.')
                    current=db.execute(
                        'SELECT COALESCE(SUM(amount_cents),0) FROM expenses '
                        'WHERE substr(expense_date,1,7)=? AND category=?',
                        (month,category)
                    ).fetchone()[0]
                    saving=int((Decimal(current)*percent/100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
                    simulation={'category':category,'percent':percent,'monthly':saving,'annual':saving*12}
                else:
                    raise ValueError('Ação financeira desconhecida.')
            except (ValueError,InvalidOperation,UnicodeDecodeError) as exc:
                db.rollback()
                flash(str(exc) or 'Confira os dados informados.','error')

        total,budget_total,categories=expense_summary(db,month)
        previous_month=(datetime.strptime(month+'-01','%Y-%m-%d')-timedelta(days=1)).strftime('%Y-%m')
        previous_total=db.execute(
            'SELECT COALESCE(SUM(amount_cents),0) FROM expenses WHERE substr(expense_date,1,7)=?',
            (previous_month,)
        ).fetchone()[0]
        budgeted_names={row['name'] for row in categories if row['budget']}
        budgeted_spend=sum(row['total'] for row in categories if row['name'] in budgeted_names)
        budget_usage=round(budgeted_spend*100/budget_total,1) if budget_total else None
        budget_balance=budget_total-budgeted_spend if budget_total else None
        variation=round((total-previous_total)*100/previous_total,1) if previous_total else None
        leader=categories[0] if categories else None
        leader_share=round(leader['total']*100/total,1) if leader and total else 0
        potential_monthly=round(leader['total']*10/100) if leader else 0

        cursor=datetime.strptime(month+'-01','%Y-%m-%d')
        month_names=['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez']
        trend=[]
        for offset in range(5,-1,-1):
            year=cursor.year
            month_number=cursor.month-offset
            while month_number<=0:
                year-=1
                month_number+=12
            key=f'{year:04d}-{month_number:02d}'
            value=db.execute(
                'SELECT COALESCE(SUM(amount_cents),0) FROM expenses WHERE substr(expense_date,1,7)=?',
                (key,)
            ).fetchone()[0]
            trend.append({'key':key,'label':f'{month_names[month_number-1]}/{str(year)[2:]}','total':value})
        trend_max=max([item['total'] for item in trend]+[1])
        for item in trend:
            item['pct']=round(item['total']*100/trend_max)

        expenses=db.execute(
            'SELECT * FROM expenses WHERE substr(expense_date,1,7)=? ORDER BY expense_date DESC,id DESC LIMIT 100',
            (month,)
        ).fetchall()
        return render_template(
            'finances.html',title='Custos e transparência',month=month,total=total,budget_total=budget_total,
            previous_total=previous_total,categories=categories,expenses=expenses,simulation=simulation,
            budget_usage=budget_usage,budget_balance=budget_balance,variation=variation,leader=leader,
            leader_share=leader_share,potential_monthly=potential_monthly,trend=trend
        )

    @app.get('/diagnostic')
    @login_required(admin=True)
    def diagnostic():
        try: status=app.extensions['face_engine'].check();ok=True
        except Exception as exc:
            app.logger.exception('Diagnóstico facial');status=str(exc) if isinstance(exc,FaceSetupError) else 'Falha técnica. Execute diagnostico_windows.bat e consulte instance/diagnostico.log.';ok=False
        return render_template('diagnostic.html',title='Diagnóstico',status=status,ok=ok)

    @app.cli.command('seed-demo')
    def seed_demo():
        database=Path(app.config['DATABASE']).resolve()
        default_database=(Path(app.instance_path)/'residence.sqlite3').resolve()
        if not os.getenv('SR_DATABASE') or database==default_database:
            raise click.ClickException(
                'Defina SR_DATABASE=instance\\demo.sqlite3 para usar '
                'um banco de demonstração separado.'
            )

        db=get_db()
        tables=(
            'people','face_profiles','access_events','permissions',
            'login_attempts','packages','expenses','budgets'
        )
        has_records=any(
            db.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
            for table in tables
        )
        if has_records:
            raise click.ClickException(
                'O banco selecionado não está vazio. Os dados existentes '
                'foram preservados; escolha um banco de demonstração novo.'
            )

        accounts=(
            (
                'Porteiro de demonstração',
                'DEMO-PORTEIRO',
                'porteiro',
                'porteiro01@securityresidence.com',
                'Porteiro123',
            ),
            (
                'Supervisor de demonstração',
                'DEMO-SUPERVISOR',
                'supervisor',
                'supervisor@securityresidence.com',
                'Supervisor123',
            ),
            (
                'Administrador de demonstração',
                'DEMO-ADMIN',
                'administrador',
                'Admin123@adm.com',
                'Admin12345',
            ),
        )
        try:
            with db:
                for name,identifier,kind,email,password in accounts:
                    password_hash=valid_password(password,password)
                    db.execute(
                        'INSERT INTO people(name,identifier,kind,email,password_hash) '
                        'VALUES (?,?,?,?,?)',
                        (
                            name,identifier,kind,email,
                            password_hash
                        )
                    )
        except (ValueError,sqlite3.IntegrityError) as exc:
            db.rollback()
            raise click.ClickException(
                'Não foi possível criar as contas de demonstração.'
            ) from exc

        click.echo(
            'Contas de demonstração criadas no banco selecionado. '
            'Use apenas localmente; as credenciais são públicas.'
        )

    @app.cli.command('create-admin')
    @click.option('--email',prompt='E-mail do administrador')
    @click.option('--name',prompt='Nome',default='Administrador')
    @click.password_option(confirmation_prompt=True)
    def create_admin(email,name,password):
        try: email=valid_email(email);hashed=valid_password(password,password)
        except ValueError as exc: raise click.ClickException(str(exc))
        db=get_db()
        if db.execute("SELECT 1 FROM people WHERE kind='administrador'").fetchone(): raise click.ClickException('Administrador já existe. Use reset-password se necessário.')
        try:
            with db: db.execute("INSERT INTO people(name,identifier,kind,email,password_hash) VALUES (?,?,'administrador',?,?)",(name,'ADMIN-'+secrets.token_hex(4),email,hashed))
        except sqlite3.IntegrityError: raise click.ClickException('Este e-mail já está cadastrado.')
        click.echo('Administrador criado. Entre pela página de login.')

    @app.cli.command('reset-password')
    @click.option('--email',prompt='E-mail')
    @click.password_option(confirmation_prompt=True)
    def reset_password(email,password):
        try: hashed=valid_password(password,password)
        except ValueError as exc: raise click.ClickException(str(exc))
        db=get_db();row=db.execute('SELECT id FROM people WHERE email=? AND password_hash IS NOT NULL',(email.strip().lower(),)).fetchone()
        if not row: raise click.ClickException('Conta não encontrada.')
        with db: db.execute('UPDATE people SET password_hash=?,auth_version=auth_version+1 WHERE id=?',(hashed,row['id']))
        click.echo('Senha redefinida; sessões anteriores invalidadas.')
    return app


if __name__=='__main__':
    from waitress import serve
    logging.basicConfig(level=logging.INFO)
    application=create_app()
    print('Security Residence V3 — http://127.0.0.1:5000 — Ctrl+C para encerrar')
    serve(application,host='127.0.0.1',port=5000,threads=4)
