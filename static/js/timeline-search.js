'use strict';
// The same literal normalization is used by message_search.py. Never inject input HTML.
window.TimelineSearch = (() => {
  const escape = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const normalize = text => String(text).normalize('NFKC').toLowerCase();
  const terms = query => [...new Set(normalize(query).trim().split(/\s+/u).filter(Boolean))];
  const segmenter = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter('ja',{granularity:'grapheme'}) : null;
  function highlight(value, query) {
    const text=String(value??''),words=terms(query);
    if(!words.length)return escape(text);
    let normalized='',positions=[];
    let offset=0;
    const segments=segmenter?Array.from(segmenter.segment(text)):Array.from(text,segment=>{const part={segment,index:offset};offset+=segment.length;return part;});
    for(const {segment,index} of segments){const n=normalize(segment);normalized+=n;for(let i=0;i<n.length;i++)positions.push([index,index+segment.length]);}
    const ranges=[];
    for(const word of words){let start=0,found;while((found=normalized.indexOf(word,start))!==-1){ranges.push([positions[found][0],positions[found+word.length-1][1]]);start=found+word.length;}}
    ranges.sort((a,b)=>a[0]-b[0]);const merged=[];
    for(const range of ranges){const last=merged.at(-1);if(last&&range[0]<=last[1])last[1]=Math.max(last[1],range[1]);else merged.push([...range]);}
    let result='',cursor=0;
    for(const [start,end] of merged){result+=escape(text.slice(cursor,start))+'<mark data-timeline-mark>'+escape(text.slice(start,end))+'</mark>';cursor=end;}
    return result+escape(text.slice(cursor));
  }
  function decorate(root,query){
    if(!root)return;
    root.querySelectorAll('mark[data-timeline-mark]').forEach(mark=>mark.replaceWith(document.createTextNode(mark.textContent)));
    root.normalize();
    if(!query)return;
    for(const element of root.querySelectorAll('[data-search-text]')){
      const walker=document.createTreeWalker(element,NodeFilter.SHOW_TEXT),nodes=[];
      while(walker.nextNode())nodes.push(walker.currentNode);
      for(const node of nodes){const html=highlight(node.textContent,query);if(!html.includes('<mark'))continue;const template=document.createElement('template');template.innerHTML=html;node.replaceWith(template.content);}
    }
  }
  function status(query,total){return query?'「'+query+'」の検索結果 '+total+'件（親投稿の件数）':'すべての連絡 '+total+'件';}
  return {escape,highlight,decorate,status};
})();
