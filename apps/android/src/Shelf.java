package com.heterokb.mobile;

import java.util.*;

/** Near-frontal cabinet. Find long contrast edges, then look for uprights within each tier.
 * No assumed grid: a missing boundary leaves that axis as a relative direction. */
final class Shelf {
    static final int N=320;
    private final List<Integer> rows;
    private final List<List<Integer>> columns=new ArrayList<>();

    Shelf(int[] pixels) {
        int[] luma=new int[N*N];
        for(int i=0;i<luma.length;i++) {
            int c=pixels[i];
            luma[i]=((c>>16&255)*3+(c>>8&255)*6+(c&255))/10;
        }
        rows=cuts(luma,true,0,N);
        int top=0;
        for(int i=0;i<=rows.size();i++) {
            int bottom=i==rows.size()?N:rows.get(i);
            columns.add(cuts(luma,false,top,bottom));
            top=bottom;
        }
    }
    private static List<Integer> cuts(int[] p,boolean horizontal,int from,int to) {
        int inset=Math.max(3,(to-from)/15);
        int stride=horizontal?N:1;
        int[] scores=new int[N];
        List<Integer> candidates=new ArrayList<>(),cuts=new ArrayList<>();
        for(int i=N/12;i<N-N/12;i++) {
            // Also try a slightly tilted divider. i is its midpoint.
            for(int rise=-20;rise<=20;rise+=2) {
                int positive=0,negative=0;
                for(int j=from+inset;j<to-inset;j++) {
                    int offset=i+Math.round((j-(from+to)/2)*rise/(float)N);
                    int k=horizontal?offset*N+j:j*N+offset;
                    int delta=p[k+stride]-p[k-stride];
                    if(delta>=26) positive++;
                    if(delta<=-26) negative++;
                }
                scores[i]=Math.max(scores[i],Math.max(positive,negative));
            }
            if(scores[i]>=.68*(to-from-2*inset)) candidates.add(i);
        }
        candidates.sort((a,b)->Integer.compare(scores[b],scores[a]));
        for(int i:candidates) {
            boolean near=false;
            for(int j:cuts) if(Math.abs(i-j)<N/10) near=true;
            if(!near) cuts.add(i);
        }
        Collections.sort(cuts);
        // Dense vertical strokes are often book spines, not partitions.
        if(!horizontal && cuts.size()>5) cuts.clear();
        return cuts;
    }
    private static int bin(List<Integer> cuts,float v) {
        int i=0;
        while(i<cuts.size() && v*N>=cuts.get(i)) i++;
        return i;
    }
    String position(float x,float y) {
        int row=bin(rows,y);
        List<Integer> cols=columns.get(row);
        String vertical=rows.isEmpty()?"":"从上第"+(row+1)+"层";
        String side=cols.isEmpty()?"":"从左第"+(bin(cols,x)+1)+"格";
        return vertical+side;
    }
}
