function benchSamples(n, start=0){
  return Array.from({length:n},(_,i)=>{
    const x=(i+start)/6200,speed=200+80*Math.sin(50*x),brake=Math.max(0,Math.cos(40*x));
    return {normalized_car_position:x,speed_kmh:speed,steering:Math.sin(20*x),rpm:Math.round(speed*30),
            gear:Math.floor(speed/50),brake,throttle:1-brake};
  });
}
(async()=>{
  const result={};
  async function measure(name,n,fn){
    const times=[];
    for(let i=0;i<n;i++){
      const start=performance.now();
      await fn(i);
      times.push(performance.now()-start);
    }
    times.sort((a,b)=>a-b);
    result[name]=[(times[(n-1)>>1]+times[n>>1])/2,times[n-1]].map(t=>+t.toFixed(2));
  }
  liveLap.samples=benchSamples(6000);
  await measure('live first',1,drawLive);
  await measure('live',20,i=>{liveLap.samples.push(...benchSamples(10,6000+i*10));drawLive()});
  $('liveScreen').classList.add('hidden');
  $('analysisScreen').classList.remove('hidden');
  analysisLaps=colors.slice(0,4).map((color,id)=>({id,color,completed:true}));
  for(const lap of analysisLaps){
    checkedLapIds.add(lap.id);
    savedLaps.set(lap.id,Promise.resolve({...lap,samples:benchSamples(6000)}));
  }
  await measure('overlay first',1,drawAnalysis);
  await measure('overlay refresh',10,drawAnalysis);
  const charts=[...$('analysisCharts').querySelectorAll('canvas')];
  if(charts.some(c=>c.series.length!==4))throw Error('Missing series');
  await measure('zoom',12,()=>{
    charts[0].viewport.zoom(.5,true);
    for(const c of charts)drawChart(c,c.series);
  });
  if(performance.memory)result.heapMiB=+(performance.memory.usedJSHeapSize/1048576).toFixed(2);
  document.body.textContent='BENCH:'+JSON.stringify(result);
})().catch(error=>{document.body.textContent=error.stack});
