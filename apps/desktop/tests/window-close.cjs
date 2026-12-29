// Windows WebView2 integration check, run via first-library.cjs --window-close.
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const path = require("node:path");

// Deliver the tray-icon 0.25.1 left-button notification to this test process only.
// This works even when Explorer puts the icon in the overflow area.
function restoreFromTray(pid, handle) {
  execFileSync("powershell.exe", ["-NoProfile", "-Command", `
    $ErrorActionPreference = "Stop"
    Add-Type -Name Tray -Namespace Test -MemberDefinition @'
      [DllImport("user32.dll", CharSet=CharSet.Unicode)]
      public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string name, string title);
      [DllImport("user32.dll")]
      public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint process);
      [DllImport("user32.dll")]
      public static extern bool IsWindowVisible(IntPtr hwnd);
      [DllImport("user32.dll")]
      public static extern bool PostMessage(IntPtr hwnd, uint message, IntPtr wp, IntPtr lp);
'@
    for ($i = 0; $i -lt 30 -and [Test.Tray]::IsWindowVisible(${handle}); $i++) {
      Start-Sleep -Milliseconds 100
    }
    if ([Test.Tray]::IsWindowVisible(${handle})) { throw "Main window is still visible" }
    $hwnd = [IntPtr]::Zero
    do {
      $hwnd = [Test.Tray]::FindWindowEx(0, $hwnd, 'tray_icon_app', $null)
      if (!$hwnd.ToInt64()) { throw "No tray icon" }
      [uint32]$owner = 0
      [void][Test.Tray]::GetWindowThreadProcessId($hwnd, [ref]$owner)
    } until ($owner -eq ${pid})
    if (![Test.Tray]::PostMessage($hwnd, 6002, 0, 0x202)) { throw "Tray click failed" }
    for ($i = 0; $i -lt 50; $i++) {
      if ([Test.Tray]::IsWindowVisible(${handle})) { exit 0 }
      Start-Sleep -Milliseconds 100
    }
    throw "Tray click did not restore window"
  `], {windowsHide:true});
}

module.exports = async ({page, child, scratch, clickNav, requestClose}) => {
  page.setDefaultTimeout(12000);
  await clickNav("general");
  const handle = execFileSync("powershell.exe", ["-NoProfile", "-Command", "(Get-Process -Id " + child.pid + ").MainWindowHandle.ToInt64()"], {windowsHide:true, encoding:"utf8"}).trim();
  const picker = page.locator("#close-action");
  const prompt = page.locator("#close-dialog[open]");
  const remember = page.locator("#close-remember");
  assert.equal(await picker.inputValue(), "ask");
  requestClose();
  await prompt.waitFor();
  await prompt.screenshot({path:path.join(scratch, "close-zh.png")});
  await remember.check();
  requestClose();
  assert.ok(await remember.isChecked());
  await page.keyboard.press("Escape");
  await prompt.waitFor({state:"hidden"});
  assert.equal(await picker.inputValue(), "ask");
  requestClose();
  await prompt.waitFor();
  assert.ok(!await remember.isChecked());
  await page.locator("#close-tray").click();
  restoreFromTray(child.pid, handle);
  assert.equal(await picker.inputValue(), "ask");
  await page.locator("#language").selectOption("en");
  await page.waitForSelector('html[lang="en"] body[data-ready="true"]');
  requestClose();
  await prompt.waitFor();
  assert.equal(await page.locator("#close-exit").innerText(), "Exit HKB");
  await prompt.screenshot({path:path.join(scratch, "close-en.png")});
  await remember.check();
  await page.locator("#close-tray").click();
  restoreFromTray(child.pid, handle);
  assert.equal(await picker.inputValue(), "tray");
  requestClose();
  restoreFromTray(child.pid, handle);
  await page.reload();
  await page.waitForSelector('body[data-ready="true"]');
  assert.equal(await picker.inputValue(), "tray");
  await picker.selectOption("ask");
  requestClose();
  await remember.check();
  // Use the same accessible button as the clean Windows upgrade check.
  execFileSync("powershell.exe", ["-NoProfile", "-Command", `
    $ErrorActionPreference = "Stop"
    Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
    $condition = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty, 'close-exit')
    $window = [Windows.Automation.AutomationElement]::FromHandle(${handle})
    $exit = $window.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
    $exit.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
  `], {windowsHide:true});
};
