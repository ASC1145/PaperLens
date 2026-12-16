
(function(){
  /* ---- 图例：点击可单独聚焦某一维度 ---- */
  var body=document.body, btns=[].slice.call(document.querySelectorAll('.lg')),
      reset=document.getElementById('lgReset');
  btns.forEach(function(b){
    b.addEventListener('click',function(){
      var dim=b.dataset.dim, cls='dim-'+dim;
      var on=body.classList.contains(cls);
      body.classList.toggle(cls,!on);
      b.setAttribute('aria-pressed', String(!on));
    });
  });
  if(reset) reset.addEventListener('click',function(){
    btns.forEach(function(b){ body.classList.remove('dim-'+b.dataset.dim); b.setAttribute('aria-pressed','false'); });
  });

  /* ---- 滚动进度条 ---- */
  var pbar=document.getElementById('pbar');
  function onScroll(){
    var h=document.documentElement, max=h.scrollHeight-h.clientHeight;
    pbar.style.width=(max>0?(h.scrollTop||document.body.scrollTop)/max*100:0)+'%';
  }
  window.addEventListener('scroll',onScroll,{passive:true});
  document.addEventListener('toggle',onScroll,true);
  document.addEventListener('load',onScroll,true);
  onScroll();

  /* ---- 章节高亮（scrollspy） ---- */
  var links=[].slice.call(document.querySelectorAll('.chapnav a')),
      targets=links.map(function(a){return document.getElementById(a.getAttribute('href').slice(1));});
  function spy(){
    var y=window.scrollY+140, idx=0;
    for(var i=0;i<targets.length;i++){ if(targets[i] && targets[i].offsetTop<=y) idx=i; }
    links.forEach(function(a,i){ a.classList.toggle('active', i===idx); });
  }
  window.addEventListener('scroll',spy,{passive:true});
  window.addEventListener('resize',spy);
  spy();

  /* ---- 平滑跳转并偏移 sticky 导航高度 ---- */
  links.forEach(function(a){
    a.addEventListener('click',function(e){
      var t=document.getElementById(a.getAttribute('href').slice(1));
      if(!t) return;
      e.preventDefault();
      var off=document.getElementById('chapnav').offsetHeight+18;
      window.scrollTo({top:t.getBoundingClientRect().top+window.scrollY-off,behavior:'smooth'});
      history.replaceState(null,'','#'+t.id);
    });
  });

  /* ---- 页码跳转。先展开目标页，再由浏览器处理锚点和返回历史。 ---- */
  function revealPage(hash){
    var page=document.getElementById(hash.slice(1));
    if(page && page.classList.contains('page-preview')) page.open=true;
  }
  document.querySelectorAll('.page-link').forEach(function(a){
    a.addEventListener('click',function(){ revealPage(a.hash); });
  });
  window.addEventListener('hashchange',function(){ revealPage(location.hash); });
  revealPage(location.hash);

  /* 本地文件或受限浏览器可能没有剪贴板权限，保留可选中的原文本。 */
  document.querySelectorAll('.extracted-data').forEach(function(panel){
    var source=panel.querySelector('.copy-source'), status=panel.querySelector('.copy-status');
    panel.querySelector('.copy-data').addEventListener('click',async function(){
      try{
        await navigator.clipboard.writeText(source.value);
        status.textContent='已复制';
      }catch(error){
        source.hidden=false;
        source.focus();
        source.select();
        status.textContent='自动复制受限，已选中文本，请手动复制。';
      }
    });
  });

  /* ---- 共用一个大图窗口，复用当前缩略图的内嵌原图。 ---- */
  var viewer=document.getElementById('image-viewer');
  if(!viewer) return;
  var image=viewer.querySelector('img'), size=document.getElementById('image-size');
  function setActualSize(actual){
    image.classList.toggle('actual',actual);
    size.textContent=actual?'适应窗口':'实际大小';
  }
  document.querySelectorAll('.zoom-trigger').forEach(function(button){
    button.addEventListener('click',function(){
      var thumb=button.querySelector('img');
      document.getElementById('image-title').textContent=thumb.alt;
      image.alt=thumb.alt;
      image.src=thumb.src;
      setActualSize(false);
      viewer.showModal();
    });
  });
  size.addEventListener('click',function(){ setActualSize(!image.classList.contains('actual')); });
  viewer.addEventListener('close',function(){ image.removeAttribute('src'); });
})();
