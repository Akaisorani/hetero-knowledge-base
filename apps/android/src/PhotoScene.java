package com.heterokb.mobile;

import java.util.*;

/** ADE20K scene surfaces in normalized photo coordinates, never shown as image coordinates. */
final class PhotoScene {
    static final int N=128;
    private final int[] map,area=new int[150];
    private int storage=-1;
    private int left=N,right=0,top=N,bottom=0;
    private Shelf shelf;
    private String furniture="";
    private final Map<String,Set<String>> items=new LinkedHashMap<>();

    PhotoScene(int[] map) {
        this.map=map;
        for(int id:map) area[id]++;
        for(int id:new int[]{62,24,10,35})
            if(visible(id,.06) && (storage<0 || area[id]>area[storage])) storage=id;
        if(storage<0) return;
        // Trim stray pixels before fitting dividers to the storage unit itself.
        int[] xs=new int[N],ys=new int[N];
        for(int i=0;i<map.length;i++) if(map[i]==storage) {xs[i%N]++;ys[i/N]++;}
        for(int i=0;i<N;i++) {
            if(xs[i]>=5) { left=Math.min(left,i);right=i+1; }
            if(ys[i]>=5) { top=Math.min(top,i);bottom=i+1; }
        }
        if(right-left<20 || bottom-top<20) storage=-1;
    }
    private boolean visible(int id,double fraction) { return area[id]>=fraction*N*N; }
    private String unit() {
        switch(storage) {
            case 62:return "书架";
            case 24:return "置物架";
            case 10:return "柜子";
            case 35:return "衣柜";
            default:return "";
        }
    }
    boolean storage() {return storage>=0;}
    int[] bounds() {return new int[]{left,top,right,bottom};}
    void shelves(Shelf layout) {shelf=layout;}
    private boolean inside(float x,float y) {
        return storage() && x*N>=left && x*N<right && y*N>=top && y*N<bottom;
    }
    private String compartment(float x,float y) {
        return unit()+(shelf==null?"":shelf.position((x*N-left)/(right-left),(y*N-top)/(bottom-top)));
    }
    private int nearby(float x,float y,int radius,int id) {
        int count=0;
        for(int j=Math.max(0,(int)(y*N)-radius);j<Math.min(N,(int)(y*N)+radius+1);j++)
            for(int i=Math.max(0,(int)(x*N)-radius);i<Math.min(N,(int)(x*N)+radius+1);i++)
                if(map[j*N+i]==id) count++;
        return count;
    }
    private static String surface(int id) {
        switch(id) {
            case 7:return "床上";
            case 15:return "桌上";
            case 19:case 30:return "椅子上";
            case 23:return "沙发上";
            case 33:return "书桌上";
            case 45:return "柜台上";
            case 64:return "茶几上";
            case 70:case 73:return "台面上";
            case 3:return "地面上";
            default:return "";
        }
    }
    // Use the object's lower contour, where it meets a supporting surface.
    private String support(float x,float base) {
        int[] votes=new int[area.length];
        int best=0,total=0;
        for(int j=Math.max(0,(int)(base*N)-1);j<Math.min(N,(int)(base*N)+5);j++)
            for(int i=Math.max(0,(int)(x*N)-4);i<Math.min(N,(int)(x*N)+5);i++) {
                int id=map[j*N+i];
                if(++votes[id]>votes[best]) best=id;
                total++;
            }
        return total>=27 && votes[best]>=total*.55 && visible(best,.04)?surface(best):"";
    }
    void add(String label,float x,float y,float base,String anchor) {
        String place="";
        if(label.equals("沙发") || label.equals("床") || label.equals("餐桌")) {
            furniture=label;
            return;
        } else if(label.equals("人物")) {
            if(storefront()) {
                for(int j=0;j<y*N;j++) {
                    int id=map[j*N+Math.min(N-1,(int)(x*N))];
                    if(id==43 || id==123) { place="店面招牌下方"; break; }
                }
            }
        } else {
            if(!anchor.isEmpty()) place=anchor+"上";
            else if(inside(x,y) && (nearby(x,y,10,storage)>16 ||
                    (storage==62 && label.equals("书本")))) place=compartment(x,y);
            else if(base<.98f) place=support(x,base);
        }
        // Listing a second instance with no location adds no useful detail.
        if(place.isEmpty()) {
            for(Set<String> labels:items.values()) if(labels.contains(label)) return;
        } else if(items.containsKey("")) items.get("").remove(label);
        items.computeIfAbsent(place,k->new LinkedHashSet<>()).add(label);
    }
    boolean sign(float x,float y) {
        return nearby(x,y,5,43)>25 || nearby(x,y,5,123)>25;
    }
    String locateText(String value,float x,float y) {
        if(inside(x,y) && (nearby(x,y,7,storage)>=8 || storage==62 && nearby(x,y,7,67)>=8))
            return compartment(x,y)+" · "+value;
        if(sign(x,y)) return "招牌 · "+value;
        return value;
    }
    private boolean storefront() {
        return (visible(43,.02) || visible(123,.02)) && (visible(45,.025) || visible(86,.02));
    }
    private String describe() {
        if(visible(43,.02) || visible(123,.02)) {
            if(storefront()) return "店面与招牌";
            if(visible(6,.04) || visible(11,.04)) return "街边标牌";
            return "标牌";
        }
        if(storage() && visible(storage,.12)) return unit();
        if(visible(100,.12)) return "海报";
        if(visible(144,.1)) return "公告栏";
        if(visible(130,.1) || visible(143,.1) || visible(89,.12)) return "屏幕";
        if(visible(71,.02) || visible(50,.05) && visible(70,.03)) return "厨房";
        if(visible(6,.08) && (visible(1,.05) || visible(11,.05))) return "街道";
        if(visible(33,.06) || visible(74,.05) && visible(15,.025)) return "办公桌";
        if(!furniture.isEmpty()) return furniture;
        if(visible(23,.15)) return "沙发区";
        if(visible(15,.12)) return "桌面";
        if(visible(7,.18)) return "床铺";
        if(visible(45,.12)) return "柜台";
        if(storage()) return unit();
        if(visible(5,.05) && visible(0,.06)) return "室内";
        return "";
    }
    String summary() {
        List<String> lines=new ArrayList<>();
        String scene=describe();
        if(!scene.isEmpty()) lines.add("场景（推测） · "+scene);
        if(!furniture.isEmpty() && !scene.equals(furniture)) lines.add("可见 · "+furniture);
        for(Map.Entry<String,Set<String>> e:items.entrySet()) {
            if(e.getValue().isEmpty()) continue;
            String place=e.getKey();
            lines.add((place.isEmpty()?"可见":place)+" · "+String.join("、",e.getValue()));
        }
        return String.join("\n",lines);
    }
}
