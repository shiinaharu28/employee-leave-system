import io
import json
import platform
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlencode
from app import Store, WebApp, BusinessError

class SystemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=tempfile.TemporaryDirectory()
        cls.base=cls.root.name+'/base.db'
        Store(cls.base).seed()
    @classmethod
    def tearDownClass(cls): cls.root.cleanup()
    def setUp(self):
        import shutil
        self.tmp=tempfile.TemporaryDirectory()
        self.path=self.tmp.name+'/test.db'
        shutil.copyfile(self.base,self.path)
        self.s=Store(self.path)
        with self.s.db() as c:
            self.users={u['username']:dict(u) for u in c.execute('SELECT * FROM users')}
        self.e=self.users['employee']; self.e2=self.users['employee2']
        self.m=self.users['manager']; self.hr=self.users['hr']
        self.web=WebApp(self.s)
    def tearDown(self): self.tmp.cleanup()
    def apply(self,**kw):
        args=dict(actor=self.e,kind='年假',start='2027-03-01',end='2027-03-02',reason='家庭事务')
        args.update(kw);return self.s.apply(**args)
    def err(self,code,func,*args,**kw):
        with self.assertRaises(BusinessError) as e: func(*args,**kw)
        self.assertEqual(code,e.exception.status)
    def request(self,path,method='GET',data=None,sid=''):
        b=urlencode(data or {}).encode(); out={}
        env={'PATH_INFO':path,'REQUEST_METHOD':method,'wsgi.input':io.BytesIO(b),'CONTENT_LENGTH':str(len(b)),'HTTP_COOKIE':'sid='+sid}
        def response(status,headers): out.update(code=int(status[:3]),headers=dict(headers))
        out['body']=b''.join(self.web(env,response));return out
    def session(self,user='employee'):
        r=self.request('/login','POST',dict(username=user,password='Demo123!'))
        sid=r['headers']['Set-Cookie'].split(';')[0][4:]
        return sid,self.web.sessions[sid]['csrf']
    def test_01_login(self):
        """正确密码登录"""
        self.assertEqual('employee',self.s.login('employee','Demo123!')['role'])
    def test_02_wrong_password(self):
        """错误密码被拒绝"""
        self.err(401,self.s.login,'employee','wrong')
    def test_03_submit_days(self):
        """正常申请，含首尾共2天"""
        self.apply();r=self.s.list_leaves(self.e)[0]
        self.assertEqual((2,'PENDING'),(r['days'],r['status']))
    def test_04_invalid_date(self):
        """不存在的日期被拒绝"""
        self.err(400,self.apply,start='2027-02-30')
    def test_05_reversed_date(self):
        """结束早于开始被拒绝"""
        self.err(400,self.apply,end='2027-02-28')
    def test_06_single_day(self):
        """同日申请计1天"""
        self.apply(end='2027-03-01');self.assertEqual(1,self.s.list_leaves(self.e)[0]['days'])
    def test_07_max_30(self):
        """30天可提交，31天被拒绝"""
        self.apply(kind='事假',end='2027-03-30')
        self.err(400,self.apply,actor=self.e2,kind='事假',end='2027-03-31')
    def test_08_cross_year(self):
        """跨年须拆分"""
        self.err(400,self.apply,start='2026-12-31',end='2027-01-01')
    def test_09_reason_boundaries(self):
        """空白和201字拒绝，200字接受"""
        self.err(400,self.apply,reason='  ');self.err(400,self.apply,reason='字'*201)
        self.apply(reason='字'*200)
    def test_10_overlap(self):
        """交叉日期及相同端点被拒绝"""
        self.apply();self.err(409,self.apply,start='2027-03-02',end='2027-03-03')
    def test_11_adjacent(self):
        """不重叠相邻日期可提交"""
        self.apply();self.apply(start='2027-03-03',end='2027-03-03')
        self.assertEqual(2,len(self.s.list_leaves(self.e)))
    def test_12_quota(self):
        """年假10天接受，再申请1天拒绝"""
        self.apply(end='2027-03-10');self.err(409,self.apply,start='2027-04-01',end='2027-04-01')
    def test_13_cancel_release(self):
        """撤销释放年假额度及日期占用"""
        lid=self.apply(end='2027-03-10');self.s.transition(self.e,lid,'CANCELLED')
        self.apply(end='2027-03-10');self.assertEqual(2,len(self.s.list_leaves(self.e)))
    def test_14_reject_release(self):
        """驳回释放额度"""
        lid=self.apply(end='2027-03-10');self.s.transition(self.m,lid,'REJECTED','请调整时间')
        self.apply(end='2027-03-10')
    def test_15_approve(self):
        """同部门主管审批成功"""
        lid=self.apply();self.s.transition(self.m,lid,'APPROVED','同意')
        self.assertEqual('APPROVED',self.s.list_leaves(self.e)[0]['status'])
    def test_16_cross_department(self):
        """跨部门主管不能审批"""
        lid=self.apply(actor=self.e2);self.err(403,self.s.transition,self.m,lid,'APPROVED')
    def test_17_hr_approve(self):
        """HR可审批其他部门"""
        lid=self.apply(actor=self.e2);self.s.transition(self.hr,lid,'APPROVED')
        self.assertEqual('APPROVED',self.s.list_leaves(self.e2)[0]['status'])
    def test_18_self_approval(self):
        """员工不能审批本人申请"""
        lid=self.apply();self.err(403,self.s.transition,self.e,lid,'APPROVED')
    def test_19_other_cancel(self):
        """不能撤销他人申请"""
        lid=self.apply();self.err(403,self.s.transition,self.e2,lid,'CANCELLED')
    def test_20_repeat(self):
        """重复审批及审批后撤销均拒绝"""
        lid=self.apply();self.s.transition(self.m,lid,'APPROVED')
        self.err(409,self.s.transition,self.hr,lid,'APPROVED')
        self.err(409,self.s.transition,self.e,lid,'CANCELLED')
    def test_21_reject_comment(self):
        """驳回意见不可为空"""
        lid=self.apply();self.err(400,self.s.transition,self.m,lid,'REJECTED')
    def test_22_visibility(self):
        """员工、主管、HR查询范围正确"""
        self.apply();self.apply(actor=self.e2)
        self.assertEqual([1,1,2],[len(self.s.list_leaves(u)) for u in [self.e,self.m,self.hr]])
    def test_23_csv(self):
        """导出权限、编码与敏感字段检查"""
        self.apply();self.err(403,self.s.export,self.e)
        data=self.s.export(self.hr).decode('utf-8-sig')
        self.assertIn('演示员工甲',data);self.assertNotIn('家庭事务',data)
    def test_24_audit(self):
        """成功操作留痕，失败操作不写入"""
        lid=self.apply();self.err(403,self.s.transition,self.e2,lid,'CANCELLED')
        self.s.transition(self.m,lid,'APPROVED')
        with self.s.db() as c: actions=[r[0] for r in c.execute('SELECT action FROM audit ORDER BY id')]
        self.assertEqual(['SUBMIT','APPROVED'],actions)
    def test_25_persistence(self):
        """重建服务对象后记录仍存在"""
        self.apply();self.assertEqual(1,len(Store(self.path).list_leaves(self.e)))
    def test_26_concurrent(self):
        """并发审批仅一次成功"""
        lid=self.apply()
        def act(u):
            try: self.s.transition(u,lid,'APPROVED');return 200
            except BusinessError as e:return e.status
        with ThreadPoolExecutor(max_workers=2) as ex: results=list(ex.map(act,[self.m,self.hr]))
        self.assertEqual([200,409],sorted(results))
    def test_27_web_login(self):
        """登录重定向、会话及退出"""
        sid,token=self.session();self.assertEqual(200,self.request('/dashboard',sid=sid)['code'])
        self.assertEqual(303,self.request('/logout','POST',{'csrf':token},sid)['code'])
        self.assertEqual(401,self.request('/dashboard',sid=sid)['code'])
    def test_28_unauthenticated(self):
        """未登录不能访问数据"""
        self.assertEqual(401,self.request('/dashboard')['code'])
        self.assertEqual(401,self.request('/export')['code'])
    def test_29_csrf(self):
        """无令牌的提交被拒绝"""
        sid,_=self.session();self.assertEqual(403,self.request('/apply','POST',{},sid)['code'])
        self.assertEqual([],self.s.list_leaves(self.e))
    def test_30_web_flow_escape(self):
        """完整Web提交审批且原因按文本转义"""
        sid,token=self.session()
        data=dict(csrf=token,kind='事假',start='2027-03-01',end='2027-03-02',reason='<script>alert(1)</script>')
        self.assertEqual(303,self.request('/apply','POST',data,sid)['code'])
        body=self.request('/dashboard',sid=sid)['body'].decode()
        self.assertIn('&lt;script&gt;',body);self.assertNotIn('<script>',body)
        ms,mt=self.session('manager')
        self.assertEqual(303,self.request('/decide','POST',dict(csrf=mt,id=1,action='APPROVED'),ms)['code'])
    def test_31_expired(self):
        """过期会话不能访问"""
        sid,_=self.session();self.web.sessions[sid]['expires']=0
        self.assertEqual(401,self.request('/dashboard',sid=sid)['code'])
    def test_32_invalid_kind_and_role(self):
        """未知假别及非员工提交被拒绝"""
        self.err(400,self.apply,kind='未知');self.err(403,self.apply,actor=self.hr)
    def test_33_missing_and_invalid_action(self):
        """不存在记录及未知状态被拒绝"""
        self.err(404,self.s.transition,self.hr,999,'APPROVED')
        lid=self.apply();self.err(400,self.s.transition,self.hr,lid,'UNKNOWN')
    def test_34_quota_by_year(self):
        """不同年度额度独立计算"""
        self.apply(end='2027-03-10');self.apply(start='2028-03-01',end='2028-03-10')
        self.assertEqual(2,len(self.s.list_leaves(self.e)))

class RecordingResult(unittest.TextTestResult):
    records=[]
    def addSuccess(self,test):
        super().addSuccess(test)
        self.records.append({'id':test._testMethodName,'description':test.shortDescription(),'result':'PASS'})
    def addFailure(self,test,err):
        super().addFailure(test,err);self.records.append({'id':test._testMethodName,'result':'FAIL'})
    def addError(self,test,err):
        super().addError(test,err);self.records.append({'id':test._testMethodName,'result':'ERROR'})

if __name__=='__main__':
    started=time.perf_counter()
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(SystemTests)
    result=unittest.TextTestRunner(verbosity=2,resultclass=RecordingResult).run(suite)
    report={'time':datetime.now().astimezone().isoformat(),'python':platform.python_version(),'platform':platform.platform(),'sqlite':sqlite3.sqlite_version,'elapsed_seconds':round(time.perf_counter()-started,3),'tests':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'cases':result.records}
    with open('test_results.json','w',encoding='utf-8') as f: json.dump(report,f,ensure_ascii=False,indent=2)
    raise SystemExit(0 if result.wasSuccessful() else 1)
