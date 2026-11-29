(function(){
  var palette = ['#2563eb','#16a34a','#dc2626','#9333ea','#ea580c','#0891b2','#4f46e5','#ca8a04','#059669','#be123c','#7c3aed','#0f766e'];
  function colorFor(i){ return palette[i % palette.length]; }
  function buildLegend(containerId, labels) {
    var el = document.getElementById(containerId);
    if(!el) return;
    el.innerHTML = '';
    labels.forEach(function(label, i){
      var item = document.createElement('span');
      item.className = 'd-inline-flex align-items-center gap-1 me-3 mb-1 small';
      var sw = document.createElement('span');
      sw.style.cssText = 'display:inline-block;width:12px;height:12px;border-radius:3px;background:' + colorFor(i) + ';flex:0 0 12px;';
      var tx = document.createElement('span');
      tx.textContent = label;
      item.appendChild(sw); item.appendChild(tx);
      el.appendChild(item);
    });
  }

  function init() {
    var el = document.getElementById('overview-chart-data');
    if(!el) return;
    if(typeof Chart === 'undefined') {
      document.querySelectorAll('#rankingChart,#rankingPercentChart').forEach(function(c){
        var p=c.parentElement; if(p) p.innerHTML='<div class="text-muted small p-3">Chart library failed to load. Please hard refresh (Ctrl+F5).</div>';
      });
      return;
    }
    var d = {};
    try { d = JSON.parse(el.textContent || '{}'); } catch(e) { return; }
    var labels = d.labels || [];
    var colors = labels.map(function(_, i){ return colorFor(i); });

    buildLegend('rankingPercentLegend', labels);

    function mk(id, cfg){
      var c = document.getElementById(id);
      if(!c) return;
      new Chart(c, cfg);
    }

    mk('rankingChart', {type:'bar', data:{labels:labels, datasets:[
      {label:'Ranking', data:d.ranking||[], backgroundColor:'rgba(22,163,74,.78)', borderColor:'rgba(22,163,74,1)', borderWidth:1},
      {label:'Not Ranking', data:d.not_ranking||[], backgroundColor:'rgba(153,27,27,.78)', borderColor:'rgba(153,27,27,1)', borderWidth:1}
    ]}, options:{responsive:true, maintainAspectRatio:false, interaction:{mode:'index',intersect:false}, plugins:{legend:{position:'top'}, tooltip:{callbacks:{title:function(items){ return items[0] ? items[0].label : ''; }}}}, scales:{x:{stacked:true, ticks:{display:false}, grid:{display:false}}, y:{stacked:true, beginAtZero:true, ticks:{precision:0}}}}});

    mk('rankingPercentChart', {type:'bar', data:{labels:labels, datasets:[
      {label:'Ranking %', data:d.ranking_percent||[], backgroundColor:colors, borderColor:colors, borderWidth:1}
    ]}, options:{responsive:true, maintainAspectRatio:false, plugins:{legend:{display:false}, tooltip:{callbacks:{title:function(items){ return items[0] ? items[0].label : ''; }}}}, scales:{x:{ticks:{display:false}, grid:{display:false}}, y:{beginAtZero:true, max:100, ticks:{callback:function(v){return v+'%';}}}}}});

    var dbg=document.getElementById('chart-debug'); if(dbg) dbg.textContent='';
  }
  var projSel = document.getElementById('overviewProjectSelect');
  if (projSel) {
    projSel.addEventListener('change', function () {
      var form = document.getElementById('overviewProjectFilter');
      if (form) form.submit();
    });
  }

  var tries=0;
  function boot(){
    if(typeof Chart !== 'undefined') { init(); return; }
    tries++;
    if(tries>100){
      document.querySelectorAll('#rankingChart,#rankingPercentChart').forEach(function(c){
        var p=c.parentElement; if(p) p.innerHTML='<div class="text-muted small p-3">Chart library failed to load. Please hard refresh (Ctrl+F5).</div>';
      });
      return;
    }
    setTimeout(boot, 50);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();