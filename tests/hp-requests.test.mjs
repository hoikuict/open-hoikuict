import assert from 'node:assert/strict'
import test from 'node:test'
import { download, visitor, guide } from '../hp/requests.mjs'

const origin = 'https://open.hoikuict.net'
const base = {
  'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/140.0.0.0 Safari/537.36',
  'sec-fetch-site': 'same-origin',
}
const nav = {...base, 'sec-fetch-mode':'navigate','sec-fetch-dest':'document','sec-fetch-user':'?1',referer:origin+'/download/'}
function context(path, headers, method='GET', cf={}) {
  const request = new Request(new URL(path,origin), {method,headers})
  Object.assign(request,{cf})
  return {request}
}
test('a user navigation gets one fixed, uncached destination',()=>{
  for (const ua of [nav['user-agent'],'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:144.0) Gecko/20100101 Firefox/144.0']) {
    const response = download(context('/get/windows',{...nav,'user-agent':ua},'GET',{botManagement:{score:0}}))
    assert.equal(response.status,302)
    assert.equal(response.headers.get('Location'),'https://github.com/hoikuict/open-hoikuict/releases/latest/download/OpenHoikuICT.exe')
    assert.match(response.headers.get('Cache-Control'), /no-store/)
    assert.equal(response.headers.get('Referrer-Policy'),'no-referrer')
  }
})
test('no redirects for direct visits, embedded requests, prefetch or automation',()=>{
  for (const overrides of [
    {'sec-fetch-site':'none'}, {'sec-fetch-site':'cross-site'}, {'sec-fetch-mode':'cors'},
    {'sec-fetch-dest':'iframe'},{'sec-fetch-user':''},{'sec-fetch-user':'?0'},
    {referer:origin+'.example/'},{purpose:'prefetch'},{'sec-purpose':'prefetch;prerender'},
    {'user-agent':'curl/8'},{'user-agent':''},{'user-agent':nav['user-agent']+' Googlebot/2.1'},
    {'user-agent':nav['user-agent']+' HeadlessChrome/140'},
  ]) {
    const response=download(context('/get/windows',{...nav,...overrides}))
    assert.equal(response.status,403)
    assert.equal(response.headers.get('Location'),null)
    assert.match(response.headers.get('Cache-Control'), /no-store/)
  }
  for(const cf of [{botManagement:{score:15}},{botManagement:{verifiedBot:true}},{verifiedBotCategory:'Search Engine Crawler'}])
    assert.equal(download(context('/get/windows',nav,'GET',cf)).status,403)
  for (const path of ['https://other.example/get/windows','/get/windows/?next=test','/get/windows?x=1','/other'])
    assert.equal(download(context(path,nav)).status,404)
  for(const method of ['HEAD','POST','OPTIONS'])assert.equal(download(context('/get/windows',nav,method)).status,405)
})
test('events have distinct methods and status codes, without identifiers or cookies',async()=>{
  const beacon={...base,'sec-fetch-dest':'image'}
  const response=visitor(context('/hp-events/visitor',beacon))
  assert.equal(response.status,200)
  assert.equal(response.headers.get('content-type'),'image/gif')
  assert.equal(response.headers.get('set-cookie'),null)
  assert.equal((await response.text()).slice(0,6),'GIF89a')
  assert.equal(visitor(context('/hp-events/visitor',nav)).status,403)
  assert.equal(visitor(context('/hp-events/visitor?name=123',beacon)).status,404)
  const post={...base,origin,'sec-fetch-dest':'empty','sec-fetch-mode':'same-origin'}
  assert.equal(guide(context('/hp-events/guide',post,'POST')).status,204)
  assert.equal(guide(context('/hp-events/guide',post)).status,405)
  assert.equal(guide(context('/hp-events/guide',{...post,origin:'https://other.example'},'POST')).status,403)
  assert.equal(guide(context('/hp-events/guide',{...post,'content-length':'12'},'POST')).status,403)
})
