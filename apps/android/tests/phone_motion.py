"""Exercise the phone source sheet in an isolated Android test package."""
import emulator as ui


def check():
    click, evaluate = ui.click, ui.evaluate
    click("phone")
    # Run the same render path as status polling with a changing snapshot.
    assert evaluate("""phoneCall("status").then(state=>{
        const hero=$(".srcHero"), row=$(".srcRow"), settings=$("#phoneAuto");
        const original=settings.checked;
        settings.click();
        $("[data-days='365']").click();
        $(".sheet").scrollTop=120;
        const scroll=$(".sheet").scrollTop;
        for(let i=1;i<=5;i++)
            phoneHome({...state,active:true,counts:{contacts:i},message:"已上传 "+i});
        const ok=hero===$(".srcHero") && row===$(".srcRow") && settings===$("#phoneAuto")
          && $(".sheet").scrollTop===scroll && settings.checked!==original
          && $(".srcHero strong").textContent==="5" && $(".srcHero small").textContent.includes("已上传 5")
          && $("[data-days='365']").getAttribute("aria-pressed")==="true";
        phoneHome(state);
        return ok && !!$("[data-act='phone:scan']");
    })""")
    click("phone:library")
    ui.fill("#phoneQuery", "sample")
    click("phone:choose")
    assert evaluate("document.querySelectorAll('#sourceChoices .srcChoice').length===10")
    click("phone:filter:notes")
    assert evaluate("phoneFilter==='notes' && $('#phoneQuery').value==='sample'")
    click("phone:choose")
    evaluate("back()")
    assert evaluate("phoneFilter==='notes' && !!$('#phoneQuery')")
    click("phone:choose")
    click("phone:filter:")
    assert evaluate("phoneFilter==='' && !$('#phoneHome')")
    click("dismiss")
    print("PASS stable sync nodes, unsaved controls, scroll position and custom source filter")


if __name__ == "__main__":
    ui.run(check)
