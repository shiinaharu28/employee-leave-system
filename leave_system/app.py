"""课程原型：员工请假与审批。仅绑定本机；Python 3.10+，无第三方依赖。"""
import csv
import hashlib
import hmac
import html
import io
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date
from http.cookies import SimpleCookie
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

LABELS = {'PENDING':'待审批', 'APPROVED':'已通过', 'REJECTED':'已驳回', 'CANCELLED':'已撤销'}
ROLES = {'employee':'员工', 'manager':'部门主管', 'hr':'人力资源'}

class BusinessError(Exception):
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)

def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 120000).hex()

class Store:
    def __init__(self, path):
        self.path = path
        with self.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
              name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('employee','manager','hr')),
              dept TEXT NOT NULL, salt TEXT NOT NULL, digest TEXT NOT NULL,
              quota INTEGER NOT NULL DEFAULT 10 CHECK(quota>=0));
            CREATE TABLE IF NOT EXISTS leaves (
              id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
              kind TEXT NOT NULL CHECK(kind IN ('年假','事假','病假')),
              start TEXT NOT NULL, end TEXT NOT NULL, days INTEGER NOT NULL CHECK(days>0),
              reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING'
                CHECK(status IN ('PENDING','APPROVED','REJECTED','CANCELLED')),
              reviewer INTEGER REFERENCES users(id), comment TEXT NOT NULL DEFAULT '',
              created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE INDEX IF NOT EXISTS idx_leave_owner_dates ON leaves(user_id,start,end);
            CREATE TABLE IF NOT EXISTS audit (
              id INTEGER PRIMARY KEY, leave_id INTEGER NOT NULL REFERENCES leaves(id),
              actor INTEGER NOT NULL REFERENCES users(id), action TEXT NOT NULL,
              at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            ''')
    @contextmanager
    def db(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        try:
            with c:
                yield c
        finally:
            c.close()
    def seed(self):
        with self.db() as c:
            for username, name, role, dept in [
                ('employee','演示员工甲','employee','综合部'),
                ('employee2','演示员工乙','employee','技术部'),
                ('manager','演示主管','manager','综合部'),
                ('hr','演示HR','hr','人力资源部')]:
                salt = secrets.token_hex(16)
                c.execute('INSERT OR IGNORE INTO users(username,name,role,dept,salt,digest) VALUES(?,?,?,?,?,?)',
                          (username,name,role,dept,salt,password_hash('Demo123!',salt)))
    def login(self, username, password):
        with self.db() as c:
            u = c.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
        if not u or not hmac.compare_digest(u['digest'], password_hash(password,u['salt'])):
            raise BusinessError('账号或密码错误',401)
        return dict(u)
    def apply(self, actor, kind, start, end, reason):
        if actor['role'] != 'employee':
            raise BusinessError('仅员工账号可以提交申请',403)
        if kind not in ('年假','事假','病假'):
            raise BusinessError('假别无效')
        try:
            a,b = date.fromisoformat(start),date.fromisoformat(end)
        except (ValueError,TypeError):
            raise BusinessError('日期格式无效')
        if a.isoformat()!=start or b.isoformat()!=end:
            raise BusinessError('日期须为YYYY-MM-DD')
        if b<a or (b-a).days+1>30:
            raise BusinessError('日期倒置或单次超过30天')
        if a.year!=b.year:
            raise BusinessError('跨年申请请分开提交')
        reason=reason.strip()
        if not 1<=len(reason)<=200:
            raise BusinessError('原因须为1至200字')
        days=(b-a).days+1
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute("SELECT 1 FROM leaves WHERE user_id=? AND status IN ('PENDING','APPROVED') AND start<=? AND end>=?",
                         (actor['id'],end,start)).fetchone():
                raise BusinessError('与待审批或已通过的申请日期重叠',409)
            if kind=='年假':
                used=c.execute("SELECT COALESCE(SUM(days),0) FROM leaves WHERE user_id=? AND kind='年假' AND substr(start,1,4)=? AND status IN ('PENDING','APPROVED')",
                               (actor['id'],str(a.year))).fetchone()[0]
                quota=c.execute('SELECT quota FROM users WHERE id=?',(actor['id'],)).fetchone()[0]
                if used+days>quota:
                    raise BusinessError('该年度年假可用额度不足',409)
            cur=c.execute('INSERT INTO leaves(user_id,kind,start,end,days,reason) VALUES(?,?,?,?,?,?)',
                          (actor['id'],kind,start,end,days,reason))
            lid=cur.lastrowid
            c.execute('INSERT INTO audit(leave_id,actor,action) VALUES(?,?,?)',(lid,actor['id'],'SUBMIT'))
            return lid
    def transition(self, actor, lid, action, comment=''):
        if action not in ('APPROVED','REJECTED','CANCELLED'):
            raise BusinessError('操作无效')
        comment=comment.strip()
        if len(comment)>200 or (action=='REJECTED' and not comment):
            raise BusinessError('驳回须填写意见，意见至多200字')
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT l.*,u.dept FROM leaves l JOIN users u ON l.user_id=u.id WHERE l.id=?',(lid,)).fetchone()
            if not row:
                raise BusinessError('申请不存在',404)
            if action=='CANCELLED':
                allowed=row['user_id']==actor['id']
            else:
                allowed=row['user_id']!=actor['id'] and (actor['role']=='hr' or
                    (actor['role']=='manager' and row['dept']==actor['dept']))
            if not allowed:
                raise BusinessError('无权处理该申请',403)
            if row['status']!='PENDING':
                raise BusinessError('该申请已处理，请刷新页面',409)
            c.execute('UPDATE leaves SET status=?,reviewer=?,comment=? WHERE id=?',
                      (action,actor['id'],comment,lid))
            c.execute('INSERT INTO audit(leave_id,actor,action) VALUES(?,?,?)',(lid,actor['id'],action))
    def list_leaves(self, actor):
        where,args='',[]
        if actor['role']=='employee':
            where,args='WHERE l.user_id=?',[actor['id']]
        elif actor['role']=='manager':
            where,args='WHERE u.dept=?',[actor['dept']]
        with self.db() as c:
            return [dict(r) for r in c.execute('SELECT l.*,u.name,u.dept FROM leaves l JOIN users u ON u.id=l.user_id '+where+' ORDER BY l.id DESC',args)]
    def export(self,actor):
        if actor['role']!='hr':
            raise BusinessError('仅HR可以导出',403)
        out=io.StringIO(); w=csv.writer(out)
        w.writerow(['申请编号','员工','部门','假别','开始日期','结束日期','天数','状态'])
        for r in self.list_leaves(actor):
            w.writerow([r[k] for k in ('id','name','dept','kind','start','end','days')]+[LABELS[r['status']]])
        return ('\ufeff'+out.getvalue()).encode('utf-8')

CSS='''body{font:16px "Microsoft YaHei",sans-serif;background:#f3f6fa;color:#18283e;margin:0}header{background:#17354d;color:white;padding:25px 6%}main{max-width:1120px;margin:28px auto;padding:0 24px}h1{font-size:25px;margin:0 0 8px}h2{font-size:20px}p{line-height:1.7}.panel{background:white;padding:24px;border:1px solid #dfe6ed;border-radius:10px;margin-bottom:24px}.stats{display:flex;gap:16px;margin-bottom:24px}.stat{background:white;padding:22px;flex:1;border-radius:10px;border-left:4px solid #338580}.stat b{display:block;font-size:28px;margin:8px 0}input,select,button{font:inherit;padding:9px;border:1px solid #b7c6d5;border-radius:5px}button{background:#246e78;color:white;cursor:pointer}label{display:inline-block;margin:8px 12px 8px 0}table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:12px 7px;border-bottom:1px solid #e3e9ef;overflow-wrap:anywhere}th{background:#edf3f7}a{color:#246e78}.inline{display:inline}.muted{color:#5f7184;font-size:14px}.tag{white-space:nowrap;color:#246e78;font-weight:bold}td form{margin:5px 0}td input{width:125px;font-size:13px}td button{font-size:13px}'''

def esc(x): return html.escape(str(x),quote=True)
def page(body):
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>员工请假与审批管理系统</title><style>'+CSS+'</style><header><h1>员工请假与审批管理系统</h1><div>HR课程设计原型</div></header><main>'+body+'</main></html>').encode('utf-8')

class WebApp:
    def __init__(self,store):
        self.store=store
        self.sessions={}
    def __call__(self,env,respond):
        path=env.get('PATH_INFO','/'); method=env.get('REQUEST_METHOD','GET')
        cookie=SimpleCookie()
        try: cookie.load(env.get('HTTP_COOKIE',''))
        except Exception: pass
        sid=cookie['sid'].value if 'sid' in cookie else ''
        session=self.sessions.get(sid)
        now=time.monotonic()
        for key in [k for k,v in self.sessions.items() if v['expires']<=now]:
            self.sessions.pop(key,None)
        if session and session['expires']<=now: session=None
        def send(code,body,headers=None,ctype='text/html; charset=utf-8'):
            names={200:'OK',303:'See Other',400:'Bad Request',401:'Unauthorized',403:'Forbidden',404:'Not Found',405:'Method Not Allowed',409:'Conflict',413:'Payload Too Large'}
            respond(str(code)+' '+names[code],[('Content-Type',ctype),('Content-Length',str(len(body))),('Cache-Control','no-store')]+(headers or []))
            return [body]
        try:
            if method not in ('GET','POST'):
                raise BusinessError('不支持的请求方法',405)
            data={}
            if method=='POST':
                try: size=int(env.get('CONTENT_LENGTH') or 0)
                except ValueError: raise BusinessError('请求长度无效')
                if size<0 or size>8192: raise BusinessError('请求体过大',413)
                try: data={k:v[0] for k,v in parse_qs(env['wsgi.input'].read(size).decode('utf-8'),keep_blank_values=True).items()}
                except UnicodeError: raise BusinessError('请求编码无效')
            if path=='/' and method=='GET':
                return send(200,page('<div class="panel"><h2>账号登录</h2><form method="post" action="/login"><p><label>账号 <input name="username" required></label></p><p><label>密码 <input type="password" name="password" required></label></p><button>登录</button></form><p class="muted">仅供本机课程演示，全部业务数据均为虚构。</p></div>'))
            if path=='/login' and method=='POST':
                u=self.store.login(data.get('username',''),data.get('password',''))
                self.sessions.pop(sid,None)
                sid=secrets.token_urlsafe(32)
                self.sessions[sid]={'user':u,'csrf':secrets.token_urlsafe(24),'expires':now+1800}
                return send(303,b'',[('Location','/dashboard'),('Set-Cookie','sid='+sid+'; HttpOnly; SameSite=Strict; Path=/')])
            if not session: raise BusinessError('请先登录或重新登录',401)
            u=session['user']; token=session['csrf']
            hidden='<input type="hidden" name="csrf" value="'+token+'">'
            if method=='POST' and not hmac.compare_digest(data.get('csrf',''),token):
                raise BusinessError('表单已失效，请刷新后重试',403)
            if path=='/dashboard' and method=='GET':
                rows=self.store.list_leaves(u)
                body='<p>'+esc(u['name'])+'　'+esc(u['dept'])+'　'+ROLES[u['role']]+'</p><form class="inline" method="post" action="/logout">'+hidden+'<button>退出登录</button></form>'
                body+='<div class="stats">'
                for label,num in [('可见申请',len(rows)),('待审批',sum(r['status']=='PENDING' for r in rows)),('已通过天数',sum(r['days'] for r in rows if r['status']=='APPROVED'))]:
                    body+='<div class="stat">'+label+'<b>'+str(num)+'</b></div>'
                body+='</div>'
                if u['role']=='employee':
                    body+='<div class="panel"><h2>提交请假申请</h2><form method="post" action="/apply">'+hidden+'<label>假别 <select name="kind"><option>年假</option><option>事假</option><option>病假</option></select></label><label>开始 <input type="date" name="start" required></label><label>结束 <input type="date" name="end" required></label><p><label>原因 <input name="reason" maxlength="200" required style="width:440px"></label><button>提交申请</button></p></form><p class="muted">按自然日计算，含首尾日期；单次最多30天；年度年假10天，待审批申请占用额度。</p></div>'
                body+='<div class="panel"><h2>申请记录</h2>'
                if u['role']=='hr': body+='<p><a href="/export">导出CSV汇总（不含请假原因）</a></p>'
                body+='<table><tr><th>编号/员工</th><th>部门/假别</th><th>日期/天数</th><th>原因</th><th>状态/意见</th><th>操作</th></tr>'
                for r in rows:
                    body+='<tr><td>#'+str(r['id'])+'<br>'+esc(r['name'])+'</td><td>'+esc(r['dept'])+'<br>'+esc(r['kind'])+'</td><td>'+r['start']+'<br>'+r['end']+' / '+str(r['days'])+'天</td><td>'+esc(r['reason'])+'</td><td class="tag">'+LABELS[r['status']]+'<br>'+esc(r['comment'])+'</td><td>'
                    if r['status']=='PENDING':
                        if r['user_id']==u['id']:
                            body+='<form method="post" action="/cancel">'+hidden+'<input type="hidden" name="id" value="'+str(r['id'])+'"><button>撤销</button></form>'
                        elif u['role'] in ('manager','hr'):
                            body+='<form method="post" action="/decide">'+hidden+'<input type="hidden" name="id" value="'+str(r['id'])+'"><input name="comment" placeholder="审批意见" maxlength="200"><br><button name="action" value="APPROVED">通过</button> <button name="action" value="REJECTED">驳回</button></form>'
                    body+='</td></tr>'
                if not rows: body+='<tr><td colspan="6">暂无申请记录</td></tr>'
                return send(200,page(body+'</table></div>'))
            if path=='/export' and method=='GET':
                return send(200,self.store.export(u),[('Content-Disposition','attachment; filename="leave_report.csv"')],'text/csv; charset=utf-8')
            if path=='/logout' and method=='POST':
                self.sessions.pop(sid,None)
                return send(303,b'',[('Location','/'),('Set-Cookie','sid=; Max-Age=0; Path=/')])
            if path=='/apply' and method=='POST':
                self.store.apply(u,data.get('kind',''),data.get('start',''),data.get('end',''),data.get('reason',''))
            elif path in ('/decide','/cancel') and method=='POST':
                try: lid=int(data.get('id',''))
                except ValueError: raise BusinessError('申请编号无效')
                action='CANCELLED' if path=='/cancel' else data.get('action','')
                if path=='/decide' and action not in ('APPROVED','REJECTED'):
                    raise BusinessError('审批操作无效')
                self.store.transition(u,lid,action,data.get('comment',''))
            else: raise BusinessError('页面不存在',404)
            return send(303,b'',[('Location','/dashboard')])
        except BusinessError as e:
            return send(e.status,page('<div class="panel"><h2>操作未完成</h2><p>'+esc(e)+'</p><a href="/dashboard">返回工作台</a>　<a href="/">重新登录</a></div>'))

if __name__=='__main__':
    store=Store(os.path.join(os.path.dirname(__file__),'leave.db'));store.seed()
    print('打开 http://127.0.0.1:8000 ，演示账号见 README.md',flush=True)
    with make_server('127.0.0.1',8000,WebApp(store)) as server:
        server.serve_forever()
