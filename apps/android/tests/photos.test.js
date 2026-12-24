const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const page=vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname,"../assets/photos.js"),"utf8"),page);

const field={
  value:"书房白柜",maxLength:100,
  setRangeText(text,start,end,mode){
    assert.equal(mode,"preserve");
    this.value=this.value.slice(0,start)+text+this.value.slice(end);
  }
};
const d={auto:"",seen:new Set(),edited:true};
const result={objects:"书架上 · 杯子",ocr:"笔记本"};
assert.ok(page.fillPhotoNote(field,d,result));
assert.equal(field.value,"书房白柜\n书架上 · 杯子\n笔记本");
field.value="书房白柜，架子上是保温壶";
assert.ok(page.fillPhotoNote(field,d,result));
assert.equal(field.value,"书房白柜，架子上是保温壶");
field.value="";
assert.ok(page.fillPhotoNote(field,d,result));
assert.equal(field.value,"");

const fresh={auto:"",seen:new Set()};
assert.ok(page.fillPhotoNote(field,fresh,{objects:"杯子"}));
assert.ok(page.fillPhotoNote(field,fresh,result));
assert.equal(field.value,"书架上 · 杯子\n笔记本");
field.value="已手动补写";
field.maxLength=6;
assert.equal(page.fillPhotoNote(field,{auto:"",seen:new Set()},result),false);
assert.equal(field.value,"已手动补写");
console.log("PASS one note, in-flight edits, deletion, reanalysis and length limit");
