/* Optional Playwright recorder: real read-only UI interactions, annotated captions. */
const fs = require('fs');
const path = require('path');
const {chromium} = require('playwright');
const out = path.resolve(process.argv[2] || 'data/demo-recording');
if(fs.existsSync(out)) throw Error('Output directory must not exist');
fs.mkdirSync(out,{recursive:true});
const base = process.env.VIDEO_AGENT_DEMO_URL || 'http://127.0.0.1:8765';
const pid = '64931878b0c44791beca591e9299ba19';
const events=[],blocked=[],errors=[];
const quick = process.argv.includes('--quick');
let page,started;
const wait = ms=>new Promise(r=>setTimeout(r,ms));
async function caption(text) {
 await page.evaluate(text=>{
  let el=document.getElementById('demo-narration');
  if(!el){el=document.createElement('div');el.id='demo-narration';el.style.cssText='position:fixed;z-index:999999;bottom:12px;left:5%;width:90%;box-sizing:border-box;padding:16px 24px;border-radius:12px;background:rgba(12,34,30,.94);color:white;text-align:center;font:24px/1.55 "PingFang SC",sans-serif;pointer-events:none;box-shadow:0 4px 20px #0004;';document.body.appendChild(el);}
  el.textContent='演示解说｜'+text;
 },text);
}
async function step(name,text,fn,seconds){
 await caption(text);if(fn)await fn();
 await caption(text);
 const at=(Date.now()-started)/1000;
 events.push({name,caption:text,start:at});
 await page.screenshot({path:path.join(out,name+'.png')});
 console.log(name,Math.round(at));
 await wait(quick?200:seconds*1000);
}
function srtTime(t){const ms=Math.floor(t*1000);return String(Math.floor(ms/3600000)).padStart(2,'0')+':'+String(Math.floor(ms/60000)%60).padStart(2,'0')+':'+String(Math.floor(ms/1000)%60).padStart(2,'0')+','+String(ms%1000).padStart(3,'0');}
(async()=>{
 const browser=await chromium.launch({headless:true});
 const context=await browser.newContext({viewport:{width:1600,height:1000},recordVideo:{dir:out,size:{width:1600,height:1000}}});
 await context.route('**/*',async route=>{
  const req=route.request(),url=new URL(req.url());
  if(url.origin===new URL(base).origin && !['GET','HEAD'].includes(req.method()) && !/^\/projects\/[^/]+\/search$/.test(url.pathname)){
   blocked.push({method:req.method(),path:url.pathname});return route.abort();
  }
  return route.continue();
 });
 page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
 started=Date.now();
 try {
  await page.goto(base);await page.addStyleTag({content:'body {padding-bottom:180px !important;}'});await page.waitForFunction(()=>document.querySelector('#connection').textContent.includes('已连接'));
  await page.selectOption('#plan',pid);await page.waitForFunction(()=>document.querySelector('#version').value==='2');
  await step('01-overview','叙片：从口播素材到可追溯粗剪。本片展示已有任务记录，无实时模型调用，无旁白。',null,10);
  await step('02-source','素材保留在本机，ASR 原文带有源视频时间。先看片段，再决定如何组织。',async()=>{
   await page.click('[data-video="96befed35ad7486e81cb960770fa5763"]');
   await page.waitForFunction(()=>document.querySelector('#player').readyState>=2);
  },9);
  await step('03-search','检索“后发优势”，返回原文和出处。这里执行真实检索请求。',async()=>{
   await page.fill('#query','后发优势');await page.selectOption('#search-method','keyword');
   await Promise.all([page.waitForResponse(r=>r.url().endsWith('/search')),page.click('#search-form button')]);
   await page.locator('#segments').scrollIntoViewIfNeeded();
  },12);
  await step('03b-agent-history','查看已完成的 Agent 任务：自然语言需求与工具执行次数均可追溯。',async()=>{
   await page.locator('[data-run="4b860aca405b4707af7b0edbccb05e47"]').scrollIntoViewIfNeeded();await page.click('[data-run="4b860aca405b4707af7b0edbccb05e47"]');await page.locator('#run-content').waitFor({state:'visible'});await page.locator('#run-details').scrollIntoViewIfNeeded();
  },12);
  await step('04-plan-v1','已有方案 v1：37.40 秒。首段在 14 秒结束，遗漏了后半句。',async()=>{
   await page.selectOption('#version','1');await page.waitForFunction(()=>document.querySelector('#plan-meta').textContent.includes('37.4'));
   await page.locator('#clips').scrollIntoViewIfNeeded();
  },12);
  await step('05-plan-v2','v2 把首段补到 17 秒，总长 40.40 秒；历史版本保持原样。',async()=>{
   await page.selectOption('#version','2');await page.waitForFunction(()=>document.querySelector('#plan-meta').textContent.includes('40.4'));
   await page.click('#diff');await page.locator('#diff-content').waitFor({state:'visible'});await page.locator('#diff-box').scrollIntoViewIfNeeded();
  },13);
  await step('06-locked','另一项已有修改记录：第一段锁定，修订须保留其来源、引用和时间字段。',async()=>{
   await page.selectOption('#plan','34e93e6a265b43f2985aa2456cd4beb6');
   await page.locator('.clip.locked').first().waitFor({state:'visible'});await page.locator('.clip.locked').first().scrollIntoViewIfNeeded();
  },11);
  await step('07-confirm','导出要求用户确认具体版本。这里只展示确认面板，不重新提交。',async()=>{
   await page.selectOption('#plan',pid);await page.waitForFunction(()=>document.querySelector('#version').value==='2');
   await page.click('#review');await page.locator('#review-dialog').waitFor({state:'visible'});
  },10);
  await page.click('[data-close="review-dialog"]');
  await step('08-export','播放已确认的 T01 v2 成片：实测 40.404 秒，附 8 条独立 SRT 字幕。',async()=>{
   const output=page.locator('[data-output="6089991603b444fba1b7fd3df1b8995b"]');await output.scrollIntoViewIfNeeded();await output.click();
   await page.locator('#player').scrollIntoViewIfNeeded();await page.waitForFunction(()=>document.querySelector('#player').readyState>=2);
   const result=await page.locator('#player').evaluate(p=>({error:p.error?.message||null,paused:p.paused}));if(result.error)throw Error(result.error);
  },23);
  await step('09-evaluation','新保留访谈：四项生成草稿，两项报告缺项；程序校验通过仍需判断内容是否合适。',async()=>{
   const summary=JSON.parse(fs.readFileSync(path.join(__dirname,'../evals/results/holdout_v1_20261015/summary.json')));
   const rows=summary.tasks.map(t=>`<tr><td>${t.task_id}</td><td>${t.human_answerable?'人工有答案':'人工无答案'}</td><td>${t.status}</td><td>${t.tokens.toLocaleString()}</td></tr>`).join('');
   await page.goto('about:blank');
   await page.setContent(`<html lang="zh"><meta charset="utf-8"><style>body{font-family:'PingFang SC',sans-serif;background:#f6f5ef;color:#23483e;padding:55px 90px}h1{font-size:44px}p{font-size:25px}table{width:100%;font-size:25px;border-collapse:collapse}td,th{padding:17px;text-align:left;border-bottom:1px solid #cbd5cc}.tag{color:#6c8169;font-size:20px}</style><div class="tag">离线评测摘要 · 以下数据来自真实结果文件</div><h1>先冻结代码，再看新素材的结果</h1><p>六项任务各运行一次，人工答案未提供给模型。</p><table><tr><th>任务</th><th>人工参考</th><th>系统结果</th><th>tokens</th></tr>${rows}</table><p>H02/H03 选段与参考不同，可有多处有效依据。<br>尚未据此计算内容准确率。</p></html>`);
  },14);
  await step('10-architecture','工程链路：本地转录 → 检索与受限工具 → 版本与校验 → 用户确认 → FFmpeg。',async()=>{
   await page.goto('about:blank');
   await page.setContent(`<html lang="zh"><meta charset="utf-8"><style>body{font-family:'PingFang SC',sans-serif;background:#f6f5ef;color:#23483e;padding:70px 85px}h1{font-size:44px}p{font-size:27px;line-height:1.8}.flow{display:flex;gap:16px;margin:65px 0}.box{border:1px solid #a7b9aa;border-radius:15px;padding:28px 15px;background:white;flex:1;font-size:25px;line-height:1.8}.label{font-size:21px;color:#6c8169}</style><div class="label">项目架构说明 · 根据实际模块绘制</div><h1>可追溯、可修改、确认后导出</h1><div class="flow"><div class="box">FastAPI<br>本地工作台</div><div class="box">本地 ASR<br>关键词 / BGE</div><div class="box">DeepSeek<br>检索与边界工具</div><div class="box">SQLite<br>版本 / 锁定 / 校验</div><div class="box">用户确认<br>FFmpeg / MP4 / SRT</div></div><p>单 Worker 串行执行，工具具有调用预算。<br>96 项工程测试最近通过；语义完整性依然需要复核。<br>本片为已有记录演示，不代表现场重新生成或新增导出。</p><p class="label">素材：中国新闻网 / 中国新闻社，来源与许可记录见项目文档。录屏包含裁剪预览和界面解说。</p></html>`);
  },16);
  const total=(Date.now()-started)/1000;
  events.forEach((e,i)=>e.end=i+1<events.length?events[i+1].start:total);
  fs.writeFileSync(path.join(out,'chapters.json'),JSON.stringify({seconds:total,events,blocked,errors,kind:'real browser UI recording plus clearly labelled evidence/architecture cards; no audio'},null,2));
  fs.writeFileSync(path.join(out,'narration-reference.srt'),events.map((e,i)=>`${i+1}\n${srtTime(e.start)} --> ${srtTime(e.end)}\n${e.caption}`).join('\n\n'));
  if(blocked.length||errors.length)throw Error('Unexpected mutation or page errors; inspect chapters.json');
 } finally {
  const video=page.video();await context.close();await video.saveAs(path.join(out,'browser-recording.webm'));await browser.close();
 }
})().catch(e=>{console.error(e);process.exit(1)});
