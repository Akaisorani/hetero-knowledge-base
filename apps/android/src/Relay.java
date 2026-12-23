package com.heterokb.mobile;

import java.io.*;
import java.math.BigInteger;
import java.net.*;
import java.security.*;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import java.security.interfaces.ECPublicKey;
import java.util.*;
import javax.crypto.*;
import javax.crypto.spec.SecretKeySpec;
import javax.net.ssl.*;
import org.json.*;
import static java.nio.charset.StandardCharsets.UTF_8;

/** 06B relay-only protocol. Each logical operation gets its own pinned TLS session. */
final class Relay implements AutoCloseable {
    private final Socket socket;
    private final DataInputStream in;
    private final DataOutputStream out;
    final String route;

    static class Failure extends IOException {
        final int status;
        Failure(String message) { this(message,0); }
        Failure(String message,int code) { super(message); status=code; }
    }

    static JSONObject obj(Object... pairs) throws JSONException {
        JSONObject data=new JSONObject();
        for(int i=0;i<pairs.length;i+=2) data.put((String)pairs[i],pairs[i+1]);
        return data;
    }

    static byte[] sha(byte[] value) throws GeneralSecurityException {
        return MessageDigest.getInstance("SHA-256").digest(value);
    }

    static String routeId(ECPublicKey key) throws GeneralSecurityException {
        byte[] x=key.getW().getAffineX().toByteArray(), point=new byte[33];
        point[0]=(byte)(key.getW().getAffineY().testBit(0) ? 3 : 2);
        int n=Math.min(x.length,32);
        System.arraycopy(x,x.length-n,point,33-n,n);
        BigInteger value=new BigInteger(1,Arrays.copyOf(sha(point),16)).shiftLeft(2);
        StringBuilder result=new StringBuilder();
        for(int i=25;i>=0;i--)
            result.append("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".charAt(value.shiftRight(5*i).intValue() & 31));
        return result.toString();
    }

    static final class Pin implements X509TrustManager {
        final String expected;
        Pin(String id) { expected=id; }
        public void checkServerTrusted(X509Certificate[] chain,String auth) throws CertificateException {
            try {
                ECPublicKey key=(ECPublicKey)chain[0].getPublicKey();
                if(key.getParams().getCurve().getField().getFieldSize()!=256 ||
                    !expected.equals(routeId(key))) throw new CertificateException();
            } catch(GeneralSecurityException | RuntimeException e) { throw new CertificateException(e); }
        }
        public void checkClientTrusted(X509Certificate[] c,String a) throws CertificateException {
            throw new CertificateException();
        }
        public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
    }

    private static Socket dial(String gateway,String request) throws IOException {
        if(!gateway.matches("[a-zA-Z0-9.-]{1,253}(:[0-9]{1,5})?")) throw new Failure("网关地址格式有误");
        String[] parts=gateway.split(":");
        int port=parts.length==2 ? Integer.parseInt(parts[1]) : 38763;
        if(port<1 || port>65535) throw new Failure("端口无效");
        Socket s=new Socket();
        try {
            s.connect(new InetSocketAddress(parts[0],port),8000);
            s.setSoTimeout(12000);
            new DataInputStream(s.getInputStream()).readFully(new byte[32]);
            s.getOutputStream().write((request+"\n").getBytes(UTF_8));
            return s;
        } catch(IOException e) { s.close(); throw e; }
    }

    static String resolve(String gateway,String id) throws Exception {
        if(id.matches("[A-Z2-7]{26}")) return id;
        if(!id.matches("[0-9]{12}")) throw new Failure("请填写 12 位服务器 ID");
        try(Socket s=dial(gateway,id+" resolve v1")) {
            byte[] data=new byte[26];
            new DataInputStream(s.getInputStream()).readFully(data);
            String route=new String(data,UTF_8);
            BigInteger value=new BigInteger(1,Arrays.copyOf(sha(data),8));
            if(!route.matches("[A-Z2-7]{26}") ||
               !value.mod(BigInteger.TEN.pow(12)).equals(new BigInteger(id)))
                throw new Failure("服务器 ID 校验失败");
            return route;
        } catch(EOFException e) { throw new Failure("未找到在线服务器，请核对 ID 和网关"); }
    }

    Relay(String gateway,String route) throws Exception {
        this.route=route;
        Socket raw=dial(gateway,route+" client connect");
        try {
            byte[] ok=new byte[3];
            new DataInputStream(raw.getInputStream()).readFully(ok);
            if(!Arrays.equals(ok,"OK\n".getBytes(UTF_8))) throw new Failure("服务器未就绪");
            SSLContext ctx=SSLContext.getInstance("TLS");
            ctx.init(null,new TrustManager[]{new Pin(route)},null);
            SSLSocket tls=(SSLSocket)ctx.getSocketFactory().createSocket(raw,"host.kb.invalid",443,true);
            tls.setEnabledProtocols(new String[]{"TLSv1.3"});
            tls.startHandshake();
            socket=tls;
            tls.setSoTimeout(50000);
            in=new DataInputStream(tls.getInputStream());
            out=new DataOutputStream(tls.getOutputStream());
            exchange(obj("ice",false)).getBoolean("ice");
        } catch(Exception e) { raw.close(); throw e; }
    }

    public void close() throws IOException { socket.close(); }

    private JSONObject exchange(JSONObject message) throws Exception {
        byte[] data=message.toString().getBytes(UTF_8);
        out.writeInt(data.length);
        out.write(data);
        out.flush();
        int size=in.readInt();
        if(size<1 || size>4194304) throw new Failure("服务器响应大小异常");
        byte[] response=new byte[size];
        in.readFully(response);
        return new JSONObject(new String(response,UTF_8));
    }

    static JSONObject compatibility(JSONObject info) throws JSONException {
        String version=info.optString("app_version","");
        if(!version.matches("[0-9]{1,6}(\\.[0-9]{1,6}){2}")) version="";
        int api=info.optInt("api_version",0);
        return obj("version",version,"api",api,"incompatible",api>0 && api!=1);
    }

    String verify(String code) throws Exception {
        if(!code.matches("[A-Z2-9]{16}")) throw new Failure("请填写 16 位加入码");
        JSONObject info=request("/v1/info",null,null,null);
        JSONObject proof=info.getJSONObject("invitation");
        long expiry=proof.getLong("expires");
        Mac mac=Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(code.getBytes(UTF_8),"HmacSHA256"));
        String tag=String.format(Locale.US,"%064x",new BigInteger(1,mac.doFinal(("HeteroKB invitation v1/"+route).getBytes(UTF_8))));
        if((expiry!=-1 && expiry<=System.currentTimeMillis()/1000) ||
           !MessageDigest.isEqual(tag.getBytes(UTF_8),proof.getString("tag").getBytes(UTF_8)))
            throw new Failure("邀请无效或已过期，请核对加入码");
        JSONObject peer=compatibility(info);
        if(peer.getBoolean("incompatible")) throw new Failure("远端 "+peer.getString("version")+
            " 协议 "+peer.getInt("api")+" 与本机协议 1 不兼容，请更新较旧的一端");
        return info.getString("host_id");
    }

    JSONObject request(String path,String token,String host,JSONObject body) throws Exception {
        JSONObject headers=obj("accept","application/json");
        if(token!=null) headers.put("authorization","Bearer "+token);
        if(host!=null) headers.put("x-heterokb-host",host).put("x-heterokb-version","1");
        JSONObject result=exchange(obj("path",path,"method",body==null?"GET":"POST",
            "headers",headers,"body",body==null?"":body.toString()));
        int status=result.getInt("status");
        switch(status) {
            case 200: return new JSONObject(result.getString("body"));
            case 401: throw new Failure("设备授权已失效，请重新加入",status);
            case 403: throw new Failure("访问被拒绝，请核对身份、权限或资料版本",status);
            case 409: throw new Failure("用户名已登记，请使用恢复密钥或设备授权码",status);
            case 429: throw new Failure("今日综合回答次数已用完",status);
            case 502: throw new Failure("模型暂时不可用",status);
            case 503: throw new Failure("服务繁忙或尚未启用综合回答",status);
            default: throw new Failure("请求未完成，请核对资料版本或服务状态",status);
        }
    }

    JSONObject tool(JSONObject grant,String name,JSONObject args) throws Exception {
        JSONObject response=request("/mcp",grant.getString("token"),null,
            obj("jsonrpc","2.0","id",1,"method","tools/call","params",obj("name",name,"arguments",args)));
        if(response.has("error") || response.getJSONObject("result").optBoolean("isError"))
            throw new Failure("云端未能执行此操作");
        return response.getJSONObject("result").getJSONObject("structuredContent");
    }
}
