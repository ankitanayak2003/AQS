import test from 'node:test';
import assert from 'node:assert/strict';
import { evaluateSyncOutcome } from '../src/utils/syncIntegrity.ts';
import { resolveAuthorizedView, getDashboardViewForRole } from '../src/utils/authMapping.ts';

test('1. Dean role routes strictly to dean-dashboard when authenticated', () => {
  const deanUser = {
    uid: 'usr_dean_1',
    email: 'dean@sode-edu.in',
    displayName: 'Dr. Sudarshan Rao',
    backendRole: 'DEAN',
    role: 'Dean' as const,
    departmentId: null,
    departmentCode: null,
    departmentName: null,
    isActive: true,
    assignedRoles: ['DEAN'],
  };

  assert.equal(getDashboardViewForRole(deanUser.role), 'dean-dashboard');
  assert.equal(resolveAuthorizedView('/dean', deanUser), 'dean-dashboard');
  // Direct URL access to Basic Science or Department Coordinator fails closed to dean-dashboard
  assert.equal(resolveAuthorizedView('/basic-science', deanUser), 'dean-dashboard');
  assert.equal(resolveAuthorizedView('/coordinator', deanUser), 'dean-dashboard');
});

test('2. Dean portal initial sync succeeds with only rooms, labs, and departments', () => {
  const deanOutcome = evaluateSyncOutcome({
    timetablesOk: true, // roomRes fulfilled
    slotsOk: true, // labRes fulfilled
    departmentsOk: true, // deptRes fulfilled
    facultyOk: true, // skipped cleanly for Dean
    subjectsOk: true, // skipped cleanly for Dean
    firstError: null,
  });

  assert.equal(deanOutcome.syncStatus, 'connected');
  assert.equal(deanOutcome.isBackendConnected, true);
  assert.equal(deanOutcome.backendSyncError, null);
});

test('3. Dean portal initial sync marks error if rooms or labs fail to load', () => {
  const deanFailed = evaluateSyncOutcome({
    timetablesOk: false, // roomRes rejected
    slotsOk: true,
    departmentsOk: true,
    facultyOk: true,
    subjectsOk: true,
    firstError: '403 Forbidden on /rooms',
  });

  assert.equal(deanFailed.syncStatus, 'error');
  assert.equal(deanFailed.isBackendConnected, false);
  assert.match(deanFailed.backendSyncError ?? '', /403 Forbidden/);
});
