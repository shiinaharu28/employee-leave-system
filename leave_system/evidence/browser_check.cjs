const {chromium}=require('C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1221-1159-0_26.1221.1159.0_x64__3k8sg7r9htsxt/dependencies/node/node_modules/playwright');
const fs=require('fs');
(async()=>{
 const runDir=fs.mkdtempSync('browser-run-');
 fs.copyFileSync('leave_system/app.py',runDir+'/app.py');
 const server=require('child_process').spawn('C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1221-1159-0_26.1221.1159.0_x64__3k8sg7r9htsxt/dependencies/python/python.exe',[runDir+'/app.py'],{windowsHide:true,stdio:'ignore'});
 try {
 await new Promise(r=>setTimeout(r,1500));
 const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
 const page=await browser.newPage({viewport:{width:1400,height:1000},deviceScaleFactor:1});
 const base='http://127.0.0.1:8000';
 async function login(user){await page.goto(base);await page.locator('[name=username]').fill(user);await page.locator('[name=password]').fill('Demo123!');await page.getByRole('button',{name:'登录',exact:true}).click();await page.waitForURL('**/dashboard');}
 async function logout(){await page.getByRole('button',{name:'退出登录'}).click();await page.waitForURL(base+'/');}
 await login('employee');
 await page.locator('[name=start]').fill('2027-04-12');await page.locator('[name=end]').fill('2027-04-13');await page.locator('[name=reason]').fill('家庭事务（课程演示数据）');
 await page.getByRole('button',{name:'提交申请'}).click();await page.waitForURL('**/dashboard');
 await page.screenshot({path:'employee.png',fullPage:true});
 await logout();await login('manager');
 await page.setViewportSize({width:1400,height:600});
 await page.locator('[name=comment]').fill('同意，已安排工作交接');
 await page.getByRole('button',{name:'通过',exact:true}).click();await page.waitForURL('**/dashboard');
 if(!(await page.locator('table').innerText()).includes('已通过'))throw Error('Approval missing');
 if(JSON.stringify(await page.locator('.stat b').allTextContents())!==JSON.stringify(['1','0','2']))throw Error('Statistics mismatch');
 await page.screenshot({path:'manager.png',fullPage:true});
 await logout();await login('hr');
 const [download]=await Promise.all([page.waitForEvent('download'),page.getByRole('link',{name:/导出CSV/}).click()]);
 await download.saveAs('browser_export.csv');
 const csv=fs.readFileSync('browser_export.csv','utf8');if(!csv.includes('已通过')||csv.includes('家庭事务'))throw Error('CSV validation failed');
 await page.screenshot({path:'hr.png',fullPage:true});
 fs.writeFileSync('browser_results.json',JSON.stringify({time:new Date().toISOString(),browser:await browser.version(),result:'PASS',flow:'员工登录 → 提交2天年假 → 主管审批 → HR导出CSV',checks:['页面显示已通过','CSV包含已通过记录','CSV不含请假原因'],screenshots:['employee.png','manager.png','hr.png']},null,2));
 await browser.close();
 } finally {server.kill();}
})();
