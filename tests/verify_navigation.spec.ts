import { test, expect } from '@playwright/test';

test.describe('Diffplane UI Navigation', () => {
  test('should login and navigate through all sidebar sections without console errors', async ({ page }) => {
    // Collect console errors
    const consoleErrors: string[] = [];
    page.on('pageerror', (err) => {
      consoleErrors.push(err.message);
    });
    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        consoleErrors.push(msg.text());
      }
    });

    // 1. Go to login page
    await page.goto('/');
    await expect(page.locator('#login-screen')).toBeVisible();

    // 2. Perform Login
    await page.fill('#username', 'admin');
    await page.fill('#password', 'adminpass');
    await page.click('#login-form button[type="submit"]');

    // 3. Wait for app dashboard to render
    await page.waitForSelector('#main-app');
    await expect(page.locator('#main-app')).toBeVisible();

    // 4. Click and verify navigation sections
    const sections = [
      { navId: '#nav-dashboard', sectionId: '#changes-section' },
      { navId: '#nav-changes', sectionId: '#changes-section' },
      { navId: '#nav-nodes', sectionId: '#receptor-nodes-section' },
      { navId: '#nav-terraform', sectionId: '#terraform-executor-section' },
      { navId: '#nav-repositories', sectionId: '#repo-config-section' },
      { navId: '#nav-ingest', sectionId: '#ingest-section' },
      { navId: '#nav-tfstate', sectionId: '#tfstate-section' },
      { navId: '#nav-notifications', sectionId: '#notifications-section' },
      { navId: '#nav-audit-log', sectionId: '#audit-log-section' }
    ];

    for (const item of sections) {
      console.log(`Clicking ${item.navId}...`);
      await page.click(item.navId);
      
      // Assert that the navigated section is visible
      await expect(page.locator(item.sectionId)).toBeVisible();
      
      // Let it settle for micro-animations
      await page.waitForTimeout(100);
    }

    // 5. Test tfstate-section subtabs
    console.log('Testing Terraform State subtabs...');
    await page.click('#nav-tfstate');
    
    // Switch to Compare tab
    await page.click('button:has-text("Compare Environments")');
    await expect(page.locator('#tfstate-compare-panel')).toBeVisible();
    
    // Switch to Viewer tab
    await page.click('button:has-text("State Resource Viewer")');
    await expect(page.locator('#tfstate-viewer-panel')).toBeVisible();

    // Check console errors at the end
    expect(consoleErrors).toEqual([]);
  });
});
