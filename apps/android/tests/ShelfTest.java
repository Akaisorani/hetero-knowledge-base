package com.heterokb.mobile;

import java.util.Arrays;

public final class ShelfTest {
    public static void main(String[] args) {
        int n=Shelf.N;
        int[] pixels=new int[n*n];
        Shelf blank=new Shelf(pixels);
        assert blank.position(.85f,.1f).isEmpty();
        for(int y=0;y<n;y++) for(int x=0;x<n;x++) {
            if(Math.abs(y-110-x/20)<4 || (y>130 && Math.abs(x-122)<3))
                pixels[y*n+x]=0xffffff;
            if(y==250 && x<130) pixels[y*n+x]=0xffffff;
        }
        Shelf grid=new Shelf(pixels);
        assert grid.position(.7f,.25f).equals("从上第1层");
        assert grid.position(.15f,.9f).equals("从上第2层从左第1格");
        assert grid.position(.48f,.7f).equals("从上第2层从左第2格");

        // Entirely off-center bookshelf: a book on the left of the unit is in
        // the right half of the image. A wall poster must not inherit its grid.
        int[] map=new int[128*128];
        for(int y=8;y<120;y++) Arrays.fill(map,y*128+72,y*128+120,62);
        PhotoScene scene=new PhotoScene(map);
        scene.shelves(grid);
        assert scene.locateText("书名",.64f,.7f).equals("书架从上第2层从左第1格 · 书名");
        assert scene.locateText("海报",.2f,.7f).equals("海报");
        scene.add("剪刀",.85f,.7f,.76f,"");
        assert scene.summary().contains("书架从上第2层从左第2格 · 剪刀");
        Arrays.fill(map,0);
        Arrays.fill(map,80*128,128*128,33);
        scene=new PhotoScene(map);
        scene.add("杯子",.3f,.53f,.625f,"");
        scene.add("时钟",.3f,.1f,.19f,"");
        assert scene.summary().contains("书桌上 · 杯子");
        assert scene.summary().contains("可见 · 时钟");
        assert !scene.summary().contains("画面");
        System.out.println("PASS shelf-relative dividers, off-unit text, surface contact and unknown locations");
    }
}
