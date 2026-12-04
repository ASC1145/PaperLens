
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
  reset.addEventListener('click',function(){
    btns.forEach(function(b){ body.classList.remove('dim-'+b.dataset.dim); b.setAttribute('aria-pressed','false'); });
  });

  /* ---- 滚动进度条 ---- */
  var pbar=document.getElementById('pbar');
  function onScroll(){
    var h=document.documentElement, max=h.scrollHeight-h.clientHeight;
    pbar.style.width=(max>0?(h.scrollTop||document.body.scrollTop)/max*100:0)+'%';
  }
  window.addEventListener('scroll',onScroll,{passive:true});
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
})();
