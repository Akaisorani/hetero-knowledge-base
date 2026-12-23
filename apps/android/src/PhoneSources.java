package com.heterokb.mobile;

import android.app.Activity;
import android.content.*;
import android.database.Cursor;
import android.graphics.*;
import android.media.MediaMetadataRetriever;
import android.net.Uri;
import android.os.Build;
import android.provider.CalendarContract.Instances;
import android.provider.CalendarContract.Events;
import android.provider.ContactsContract.Data;
import android.provider.ContactsContract.CommonDataKinds.*;
import android.provider.DocumentsContract;
import android.provider.DocumentsContract.Document;
import android.provider.MediaStore;
import android.provider.MediaStore.MediaColumns;
import android.util.Xml;
import org.xmlpull.v1.XmlPullParser;
import org.json.JSONObject;
import java.io.*;
import java.text.SimpleDateFormat;
import java.util.*;
import java.util.regex.Pattern;
import static android.Manifest.permission.*;
import static java.nio.charset.StandardCharsets.UTF_8;

/** Read-only system providers and explicitly selected export directories. */
final class PhoneSources implements AutoCloseable {
    static final String[] NAMES={"calendar","contacts","images","videos","notes","chat","sms"};
    private static final String[] LABELS={"日程","联系人","图片","视频","笔记","聊天","短信"};
    static String label(String s) { return LABELS[Arrays.asList(NAMES).indexOf(s)]; }
    static final int TREE=400,PERMISSION=390;
    static boolean folderRequest(int code) { return code>=TREE+4 && code<TREE+NAMES.length; }
    private static String permission(String s) {
        switch(s) {
            case "calendar": return READ_CALENDAR;
            case "contacts": return READ_CONTACTS;
            case "images": return Build.VERSION.SDK_INT>=33?READ_MEDIA_IMAGES:READ_EXTERNAL_STORAGE;
            case "videos": return Build.VERSION.SDK_INT>=33?READ_MEDIA_VIDEO:READ_EXTERNAL_STORAGE;
            default: return null;
        }
    }
    private static boolean partial(String s) {
        return Build.VERSION.SDK_INT>=34 && (s.equals("images") || s.equals("videos"));
    }
    static int access(Context c,JSONObject cfg,String s) {
        String p=permission(s);
        if(p!=null) {
            if(c.checkSelfPermission(p)==0) return 1;
            return partial(s) && c.checkSelfPermission(READ_MEDIA_VISUAL_USER_SELECTED)==0?2:0;
        }
        for(UriPermission grant:c.getContentResolver().getPersistedUriPermissions())
            if(grant.isReadPermission() && grant.getUri().toString().equals(cfg.optString(s+"Uri"))) return 1;
        return 0;
    }
    static void ask(Main a,String s) {
        int index=Arrays.asList(NAMES).indexOf(s);
        if(index<0) return;
        String p=permission(s);
        try {
            if(p==null) a.startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION),TREE+index);
            else if(access(a,new JSONObject(),s)==1)
                a.startActivity(new Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,Uri.parse("package:"+a.getPackageName())));
            else a.requestPermissions(partial(s)?new String[]{p,READ_MEDIA_VISUAL_USER_SELECTED}:new String[]{p},PERMISSION);
        } catch(ActivityNotFoundException e) { a.send("toast('系统选择器不可用')"); }
    }

    private final Context context;
    private final ContentResolver resolver;
    private final PhoneStore.Scan scan;
    private final long from,to;
    private final SimpleDateFormat date=new SimpleDateFormat("yyyy-MM-dd HH:mm",Locale.ROOT);
    private PhoneOcr ocr;
    PhoneSources(Context c,PhoneStore.Scan scan) {
        context=c; resolver=c.getContentResolver(); this.scan=scan;
        long range=scan.cfg.optInt("days",30)*86400000L,now=System.currentTimeMillis();
        from=now-range; to=now+range;
    }
    public void close() { if(ocr!=null) ocr.close(); }
    void read(String s) throws Exception {
        switch(s) {
            case "calendar": calendar(); break;
            case "contacts": contacts(); break;
            case "images": case "videos": media(s); break;
            default: exports(s,Uri.parse(scan.cfg.getString(s+"Uri")));
        }
    }
    private static String text(Cursor c,int i) { return c.isNull(i)?"":c.getString(i).trim(); }
    private void calendar() throws Exception {
        String[] columns={Instances.EVENT_ID,Instances.TITLE,Instances.BEGIN,Instances.END,Instances.EVENT_LOCATION,
            Instances.DESCRIPTION,Instances.ALL_DAY,Instances.STATUS,Instances.RRULE,Instances.RDATE,Instances.ORIGINAL_INSTANCE_TIME,Instances.ORIGINAL_ID};
        SimpleDateFormat day=new SimpleDateFormat("yyyy-MM-dd",Locale.ROOT);
        day.setTimeZone(TimeZone.getTimeZone("UTC"));
        try(Cursor c=Instances.query(resolver,columns,from,to)) {
            while(c.moveToNext()) {
                scan.check();
                boolean cancelled=c.getInt(7)==Instances.STATUS_CANCELED;
                long begin=c.getLong(2),end=c.getLong(3);
                String when=c.getInt(6)!=0?day.format(new Date(begin))+" 至 "+day.format(new Date(Math.max(begin,end-1)))+" 全天":
                    date.format(new Date(begin))+" 至 "+date.format(new Date(end));
                String title=text(c,1);
                String event=c.getString(0), key=event+"/"+begin;
                if(!c.isNull(10) && !c.isNull(11)) key=c.getString(11)+"/"+c.getLong(10);
                else if(text(c,8).isEmpty() && text(c,9).isEmpty()){
                    // A one-off event keeps its identity after a time change.
                    key="event/"+event;
                    scan.adoptCalendarKey(event+"/"+begin,key);
                }
                if(cancelled) { scan.cancelEvent(key); continue; }
                scan.add("calendar",key,"日程 · "+title,
                    (title+"\n"+when+"\n"+text(c,4)+"\n"+text(c,5)).trim());
            }
        }
        // Providers omit cancellations from Instances. Absence alone is not cancellation.
        String filter=Events.STATUS+"=? AND "+Events.DELETED+"=0 AND "+Events.DTSTART+" BETWEEN ? AND ?";
        try(Cursor c=resolver.query(Events.CONTENT_URI,new String[]{Events._ID,Events.DTSTART,
                Events.RRULE,Events.RDATE,Events.ORIGINAL_INSTANCE_TIME,Events.ORIGINAL_ID},filter,
                new String[]{""+Events.STATUS_CANCELED,""+from,""+to},null)){
            while(c!=null && c.moveToNext()){
                scan.check();
                if(!c.isNull(4) && !c.isNull(5)) scan.cancelEvent(c.getString(5)+"/"+c.getLong(4));
                else if(text(c,2).isEmpty() && text(c,3).isEmpty()){
                    String key="event/"+c.getString(0);
                    scan.adoptCalendarKey(c.getString(0)+"/"+c.getLong(1),key);
                    scan.cancelEvent(key);
                }
            }
        }
    }
    private void contacts() throws Exception {
        String[] columns={Data.CONTACT_ID,Data.DISPLAY_NAME,Data.MIMETYPE,Data.DATA1};
        String[] types={Phone.CONTENT_ITEM_TYPE,Email.CONTENT_ITEM_TYPE,Organization.CONTENT_ITEM_TYPE,StructuredName.CONTENT_ITEM_TYPE};
        String last="",name="";
        Set<String> fields=new TreeSet<>();
        try(Cursor c=resolver.query(Data.CONTENT_URI,columns,Data.MIMETYPE+" IN (?,?,?,?)",types,Data.CONTACT_ID+" ASC")) {
            while(c.moveToNext()) {
                scan.check();
                if(!last.equals(c.getString(0))) {
                    if(!last.isEmpty()) contact(last,name,fields);
                    last=c.getString(0); name=text(c,1); fields.clear();
                }
                String value=text(c,3),type=text(c,2);
                if(value.isEmpty() || type.equals(types[3])) continue;
                fields.add((type.equals(types[0])?"电话 ":type.equals(types[1])?"邮件 ":"单位 ")+value);
            }
        }
        if(!last.isEmpty()) contact(last,name,fields);
    }
    private void contact(String key,String name,Set<String> fields) throws Exception {
        scan.add("contacts",key,"联系人 · "+name,(name+"\n"+String.join("\n",fields)).trim());
    }

    private void media(String s) throws Exception {
        boolean video=s.equals("videos"),recognize=Models.ocr.status(context)==100;
        Uri collection=video?MediaStore.Video.Media.EXTERNAL_CONTENT_URI:MediaStore.Images.Media.EXTERNAL_CONTENT_URI;
        String[] columns={MediaColumns._ID,MediaColumns.DISPLAY_NAME,MediaColumns.DATE_MODIFIED,
            MediaColumns.SIZE,MediaColumns.DURATION,MediaColumns.MIME_TYPE,MediaColumns.VOLUME_NAME};
        String selection=MediaColumns.IS_PENDING+"=0 AND "+MediaColumns.DATE_MODIFIED+">=?"+
            (Build.VERSION.SDK_INT>=30?" AND "+MediaColumns.IS_TRASHED+"=0":"");
        try(Cursor c=resolver.query(collection,columns,selection,new String[]{""+(from/1000)},MediaColumns.DATE_MODIFIED+" DESC")) {
            while(c.moveToNext()) {
                scan.check();
                Uri uri=ContentUris.withAppendedId(collection,c.getLong(0));
                String title=label(s)+" · "+text(c,1);
                long duration=c.getLong(4);
                String info=title+"\n修改于 "+date.format(new Date(c.getLong(2)*1000))+" · "+text(c,5)+
                    (video?" · 时长 "+duration/1000+" 秒":"");
                String version=info+"/"+c.getLong(2)+"/"+c.getLong(3)+"/"+recognize;
                try {
                    scan.add(s,text(c,6)+"/"+c.getLong(0),title,version,()->{
                        if(!recognize) return info;
                        String content=recognize(uri,video,duration);
                        return content.isEmpty()?info:info+"\n画面文字\n"+content;
                    },recognize);
                } catch(IOException | IllegalArgumentException e) {
                    scan.skipped++; scan.warnings.add("部分媒体无法解码");
                }
            }
        }
    }
    private String recognize(Uri uri,boolean video,long duration) throws Exception {
        if(ocr==null) ocr=new PhoneOcr(Models.ocrFile(context));
        if(!video) {
            Bitmap b=ImageDecoder.decodeBitmap(ImageDecoder.createSource(resolver,uri),(decoder,info,src)->{
                int w=info.getSize().getWidth(),h=info.getSize().getHeight();
                double r=Math.min(1,1440.0/Math.max(w,h));
                decoder.setAllocator(ImageDecoder.ALLOCATOR_SOFTWARE);
                decoder.setTargetSize(Math.max(1,(int)(w*r)),Math.max(1,(int)(h*r)));
            });
            try { return ocr.read(b); } finally { b.recycle(); }
        }
        MediaMetadataRetriever r=new MediaMetadataRetriever();
        try {
            r.setDataSource(context,uri);
            Set<String> lines=new LinkedHashSet<>();
            for(long t:new long[]{0,duration*500}) {
                scan.check();
                Bitmap b=r.getScaledFrameAtTime(t,MediaMetadataRetriever.OPTION_CLOSEST,1280,1280);
                if(b!=null) {
                    try { lines.addAll(Arrays.asList(ocr.read(b).split("\n"))); } finally { b.recycle(); }
                }
            }
            return String.join("\n",lines).trim();
        } finally { r.release(); }
    }

    private static final Pattern CODE=Pattern.compile("验证码|驗證碼|动态码|动态密码|校验码|一次性密码|登录码|安全码|verification code|security code|one.time (?:code|password)|\\bOTP\\b|passcode",Pattern.CASE_INSENSITIVE);
    private void exports(String s,Uri tree) throws Exception {
        Uri children=DocumentsContract.buildChildDocumentsUriUsingTree(tree,DocumentsContract.getTreeDocumentId(tree));
        String[] columns={Document.COLUMN_DOCUMENT_ID,Document.COLUMN_DISPLAY_NAME,Document.COLUMN_SIZE,Document.COLUMN_LAST_MODIFIED,Document.COLUMN_MIME_TYPE};
        try(Cursor c=resolver.query(children,columns,null,null,null)) {
            while(c.moveToNext()) {
                scan.check();
                if(Document.MIME_TYPE_DIR.equals(text(c,4))) continue;
                String name=text(c,1),ext=name.toLowerCase(Locale.ROOT);
                boolean xml=s.equals("sms") && ext.endsWith(".xml");
                if(!xml && !ext.matches(".*\\.(md|txt|csv|tsv)$")) continue;
                if(c.getLong(2)>16777216) { scan.skipped++; scan.warnings.add("文件超过 16 MB"); continue; }
                Uri doc=DocumentsContract.buildDocumentUriUsingTree(tree,c.getString(0));
                String file=scan.hash(s+"/"+doc);
                String stamp=c.isNull(2) || c.getLong(3)<=0?"":scan.hash(file+"/"+name+"/"+c.getLong(2)+"/"+
                    c.getLong(3)+"/"+scan.cfg.optInt(s)+"/"+scan.cfg.optString(s+"Account"));
                if(scan.cached(file,stamp)) continue;
                try(InputStream in=resolver.openInputStream(doc)) {
                    if(in==null) throw new IOException();
                    InputStream limited=new FilterInputStream(in) {
                        int remaining=16777216;
                        public int read() throws IOException {
                            int n=super.read(); if(n!=-1 && --remaining<0) throw new IOException(); return n;
                        }
                        public int read(byte[] b,int off,int len) throws IOException {
                            int n=super.read(b,off,len);
                            if(n>0 && (remaining-=n)<0) throw new IOException(); return n;
                        }
                    };
                    if(xml) messages(limited,name,doc.toString());
                    else plain(limited,s,name,doc.toString());
                    scan.remember(file,s,stamp);
                } catch(IOException | org.xmlpull.v1.XmlPullParserException e) {
                    scan.skipped++; scan.warnings.add("部分导出文件无法解析");
                }
            }
        }
    }
    private void plain(InputStream in,String s,String name,String key) throws Exception {
        BufferedReader lines=new BufferedReader(new InputStreamReader(in,UTF_8.newDecoder()));
        String title=label(s)+" · "+name;
        boolean notes=s.equals("notes");
        StringBuilder chunk=new StringBuilder();
        int part=0;
        for(String line;(line=lines.readLine())!=null;) {
            scan.check();
            line=line.replace("\ufeff","").trim();
            if(line.isEmpty()) continue;
            if(!notes && CODE.matcher(line).find()) { scan.skipped++; continue; }
            for(int start=0;start<line.length();start+=12000) {
                String piece=line.substring(start,Math.min(line.length(),start+12000));
                if(!notes) {
                    scan.add(s,key+"/"+(part++),title,title+"\n"+piece);
                    continue;
                }
                if(chunk.length()+piece.length()>=15000) {
                    scan.add(s,key+"/"+(part++),title,title+"\n"+chunk);
                    chunk.setLength(0);
                }
                chunk.append(piece).append('\n');
            }
        }
        if(chunk.length()>0) scan.add(s,key+"/"+part,title,title+"\n"+chunk);
    }
    private void messages(InputStream in,String name,String key) throws Exception {
        XmlPullParser parser=Xml.newPullParser();
        parser.setFeature(XmlPullParser.FEATURE_PROCESS_DOCDECL,false);
        parser.setInput(in,"UTF-8");
        for(int event=parser.nextToken();event!=XmlPullParser.END_DOCUMENT;event=parser.nextToken()) {
            scan.check();
            if(event==XmlPullParser.DOCDECL) throw new IOException();
            if(event!=XmlPullParser.START_TAG || !"sms".equals(parser.getName())) continue;
            String address=parser.getAttributeValue(null,"address"),body=parser.getAttributeValue(null,"body");
            String time=parser.getAttributeValue(null,"date");
            if(body==null || CODE.matcher(body).find()) { scan.skipped++; continue; }
            String when="";
            try { when=date.format(new Date(Long.parseLong(time))); } catch(NumberFormatException ignored) {}
            String title="短信 · "+(address==null?name:address);
            scan.add("sms",key+"/"+time+"/"+address+"/"+body,title,title+"\n"+when+"\n"+body);
        }
    }
}
