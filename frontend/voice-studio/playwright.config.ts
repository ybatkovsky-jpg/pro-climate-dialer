import { defineConfig, devices } from '@playwright/test';
import { resolve } from 'node:path';
export default defineConfig({
 testDir:'./e2e', fullyParallel:false, workers:1, retries:0, timeout:30000,
 reporter:[['list'],['html',{open:'never'}]],
 use:{ ...devices['Desktop Chrome'], baseURL:'http://localhost:5173', launchOptions:{args:['--use-fake-device-for-media-stream']}, trace:'retain-on-failure', screenshot:'only-on-failure' },
 webServer:[
  {command:'python frontend/voice-studio/e2e/server.py',cwd:resolve(import.meta.dirname,'../..'),url:'http://127.0.0.1:8081/studio/api/v1/health',reuseExistingServer:false,timeout:60000},
  {command:'npm run dev',cwd:import.meta.dirname,url:'http://localhost:5173',reuseExistingServer:false,timeout:60000}
 ]
});
