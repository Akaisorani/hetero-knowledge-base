// Run in a rendered desktop window. Measure the transform of actual canvas
// circles, not CSS dimensions or application state.
async () => {
  const canvas=document.querySelector("#graph-canvas");
  const ctx=canvas.getContext("2d");
  const arc=ctx.arc,clear=ctx.clearRect;
  let dots=[];
  ctx.clearRect=function(...args){dots=[];return clear.apply(this,args);};
  ctx.arc=function(x,y,r,...rest){
    const m=this.getTransform(),p=m.transformPoint({x,y});
    dots.push([p.x/devicePixelRatio,p.y/devicePixelRatio,r*m.a/devicePixelRatio]);
    return arc.call(this,x,y,r,...rest);
  };
  const wheel=(deltaY)=>{
    const box=canvas.getBoundingClientRect();
    const event=new WheelEvent("wheel",{clientX:Math.round(box.left+75),clientY:Math.round(box.top+120),deltaY,cancelable:true});
    canvas.dispatchEvent(event);
    return dots;
  };
  try {
    const before=wheel(100),after=wheel(-100);
    if(before.length<2 || after.length!==before.length)throw Error("missing graph");
    const delta=Math.max(...before.map(([x,y],i)=>Math.hypot(
      (x-75)*1.12+75-after[i][0],(y-120)*1.12+120-after[i][1])));
    if(delta>2)throw Error("zoom anchor moved by "+delta);
    document.querySelector("#graph-full").click();
    await new Promise(resolve=>setTimeout(resolve,350));
    const xs=dots.map(([x])=>x),ys=dots.map(([,y])=>y);
    const cx=(Math.max(...xs)+Math.min(...xs))/2,cy=(Math.max(...ys)+Math.min(...ys))/2;
    if (Math.abs(cx-canvas.clientWidth/2)>4 || Math.abs(cy-canvas.clientHeight/2)>50) throw Error("resize failed to center");
    const radius=dots[0][2];
    for(let i=0;i<24;i++)wheel(100);
    if(dots[0][2]>=radius*.3)throw Error("test did not shrink the graph");
    for(let n=0;n<4;n++){
      document.querySelector("#graph-full").click();
      await new Promise(resolve=>setTimeout(resolve,120));
    }
    if (Math.abs(dots[0][2]-radius)>.5 || dots[0][2]<8) throw Error("reopen lost node scale");
    return {count:dots.length,delta,cx,cy,radius,width:canvas.clientWidth,height:canvas.clientHeight};
  } finally {ctx.arc=arc;ctx.clearRect=clear;}
}
