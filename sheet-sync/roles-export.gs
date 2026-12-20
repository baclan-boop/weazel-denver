// Google Apps Script: отдаёт лист «Settings» боту в виде CSV по секретному токену.
// 1) Расширения → Apps Script → вставьте этот код, замените TOKEN на свою длинную случайную строку.
// 2) Развернуть → Новое развертывание → Веб-приложение:
//      «Выполнять как»: я;  «У кого есть доступ»: все.
// 3) Ссылку из развертывания + «?token=ВАШ_ТОКЕН» положите в переменную SHEET_CSV_URL на Render.
// Если лист называется иначе, поменяйте SHEET_NAME.
const TOKEN = 'ПРИДУМАЙТЕ-ДЛИННЫЙ-СЛУЧАЙНЫЙ-ТОКЕН';
const SHEET_NAME = 'Settings';

function doGet(e) {
  if (!e || e.parameter.token !== TOKEN) {
    return ContentService.createTextOutput('forbidden');
  }
  const sheet = SpreadsheetApp.getActive().getSheetByName(SHEET_NAME);
  const rows = sheet.getDataRange().getDisplayValues();
  const csv = rows
    .map(r => r.map(c => '"' + String(c).replace(/"/g, '""') + '"').join(','))
    .join('\n');
  return ContentService.createTextOutput(csv).setMimeType(ContentService.MimeType.CSV);
}
