import assert from 'node:assert/strict';
import {writeFile} from 'node:fs/promises';
import {spawn} from 'node:child_process';
const origin='http://localhost:4210';
const target=await fetch(`http://localhost:9555/json/new?${encodeURIComponent(origin)}`,{method:'PUT'}).then(response=>response.json());
const socket=new WebSocket(target.webSocketDebuggerUrl);await new Promise(resolve=>socket.addEventListener('open',resolve,{once:true}));
let id=0,fixture;const pending=new Map(),errors=[];
socket.addEventListener('message',({data})=>{const message=JSON.parse(data);if(message.id){const promise=pending.get(message.id);pending.delete(message.id);message.error?promise.reject(new Error(message.error.message)):promise.resolve(message.result);}if(message.method==='Runtime.exceptionThrown')errors.push(message.params.exceptionDetails.text);});
const call=(method,params={})=>new Promise((resolve,reject)=>{const seq=++id;pending.set(seq,{resolve,reject});socket.send(JSON.stringify({id:seq,method,params}));});
const evaluate=async expression=>{const response=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(response.exceptionDetails)throw new Error(response.exceptionDetails.exception?.description??'Browser evaluation failed');return response.result.value;};
async function until(expression){for(let i=0;i<120;i++){if(await evaluate(expression))return;await new Promise(resolve=>setTimeout(resolve,100));}throw new Error('Timed out: '+expression);}
const click=selector=>evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
const scrub=value=>evaluate(`document.querySelector('#tick').value=${value};document.querySelector('#tick').dispatchEvent(new Event('input'));`);
async function screenshot(name){const{data}=await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});await writeFile(`/tmp/${name}.png`,Buffer.from(data,'base64'));}
try{
  await call('Runtime.enable');await call('Page.enable');await call('Emulation.setDeviceMetricsOverride',{width:1440,height:1100,deviceScaleFactor:1,mobile:false});
  await call('Page.navigate',{url:origin});await until(`document.querySelector('.stats')!==null`);
  assert.equal(await evaluate(`document.querySelector('#mode').textContent`),'RECORDED SIMULATION');await screenshot('field-beacon-desktop');
  await scrub(18);assert.ok(await evaluate(`document.querySelector('.device-facts').textContent.includes('ack lost')`));
  await scrub(19);assert.ok(await evaluate(`document.querySelector('.stat:last-child small').textContent.includes('11 matching retries')`));assert.equal(await evaluate(`document.querySelectorAll('.stat')[2].querySelector('strong').textContent`),'0');
  await evaluate(`document.querySelector('#scenario').value='sensor';document.querySelector('#scenario').dispatchEvent(new Event('change'));`);await scrub(10);
  assert.ok(await evaluate(`document.querySelector('.stats').textContent.includes('Sensor fault')`));assert.equal(await evaluate(`document.querySelector('.stat:first-child strong').textContent`),'—');assert.ok(await evaluate(`document.querySelectorAll('.chart .missing').length>0`));
  await click('[data-action="play"]');await new Promise(resolve=>setTimeout(resolve,800));await click('[data-action="play"]');assert.ok(Number(await evaluate(`document.querySelector('#tick').value`))>10);
  await click('[data-action="guide"]');assert.equal(await evaluate(`document.querySelector('#guide').open`),true);await click('[data-action="close-guide"]');
  await call('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});assert.equal(await evaluate(`document.documentElement.scrollWidth<=innerWidth`),true);await screenshot('field-beacon-mobile');
  fixture=spawn('python3',['scripts/serve_fixture.py'],{stdio:['ignore','pipe','pipe']});
  const port=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(new Error('Fixture server startup timed out')),5000);fixture.once('error',reject);fixture.stdout.once('data',data=>{clearTimeout(timer);resolve(JSON.parse(String(data)).port);});});
  await call('Page.navigate',{url:`http://127.0.0.1:${port}`});await until(`document.querySelector('#mode')?.textContent==='COLLECTOR DATA' && document.querySelector('.device-facts')?.textContent.includes('Linux CPU thermal')`);
  assert.ok(await evaluate(`document.querySelector('.stat:first-child strong').textContent.includes('43.5')`));assert.equal(await evaluate(`document.querySelectorAll('.stat')[2].querySelector('strong').textContent`),'Not reported');
  await click('[data-action="switch"]');assert.equal(await evaluate(`document.querySelector('#mode').textContent`),'RECORDED SIMULATION');
  await click('[data-action="switch"]');
  await new Promise(resolve=>{fixture.once('exit',resolve);fixture.kill('SIGTERM');});fixture=null;
  await until(`document.querySelector('#notice').textContent.includes('Collector unreachable')`);assert.ok(await evaluate(`document.querySelector('.stats').textContent.includes('Stale telemetry')`));
  assert.deepEqual(errors,[]);console.log('Browser checks passed: recorded replay controls, dedupe evidence, sensor gaps, playback, guide, mobile layout, fixture-driven collector view and disconnected-collector state. No physical hardware was used.');
}finally{if(fixture)fixture.kill('SIGTERM');socket.close();await fetch(`http://localhost:9555/json/close/${target.id}`);}
