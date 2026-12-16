import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  getDashboardViewForRole,
  mapBackendRoleToUiRole,
  resolveAuthenticatedIdentity,
  resolveAuthorizedView,
  type BackendMePayload,
} from '../src/utils/authMapping.ts';

const SRC_ROOT = path.resolve(import.meta.dirname, '../src');

test('1. RoleSelector excludes Principal and Student and retains all 5 operational roles', () => {
  const src = fs.readFileSync(path.join(SRC_ROOT, 'components/login/RoleSelector.tsx'), 'utf-8');
  assert.equal(src.includes("id: 'Principal'"), false);
  assert.equal(src.includes("id: 'Student'"), false);
  for (const role of [
    "id: 'Dean'",
    "id: 'HOD'",
    "id: 'Basic Science Coordinator'",
    "id: 'Department Coordinator'",
    "id: 'Faculty'",
  ]) {
    assert.ok(src.includes(role), `Expected ${role} to remain in RoleSelector`);
  }
});

test('2. LoginPage and LoginForm no longer expose StudentRegistration or Register as Student CTA', () => {
  const loginPage = fs.readFileSync(path.join(SRC_ROOT, 'pages/LoginPage.tsx'), 'utf-8');
  const loginForm = fs.readFileSync(path.join(SRC_ROOT, 'components/login/LoginForm.tsx'), 'utf-8');
  assert.equal(loginPage.includes('StudentRegistration'), false);
  assert.equal(loginPage.includes('student-registration'), false);
  assert.equal(loginForm.includes('Register as Student'), false);
  assert.equal(loginForm.includes('onNavigateToStudentRegistration'), false);
});

test('3. Historical Principal and Student auth mappings remain backward-compatible', () => {
  assert.equal(mapBackendRoleToUiRole('PRINCIPAL'), 'Principal');
  assert.equal(mapBackendRoleToUiRole('STUDENT_VIEWER'), 'Student');
  assert.equal(
    resolveAuthorizedView('/principal', {
      uid: 'p1',
      email: 'p@sode-edu.in',
      displayName: 'Principal',
      backendRole: 'PRINCIPAL',
      role: 'Principal',
      departmentId: null,
      departmentCode: null,
      departmentName: null,
      isActive: true,
    }),
    'principal-dashboard'
  );
});

function makeMePayload(overrides: Partial<BackendMePayload>): BackendMePayload {
  return {
    uid: 'u_1',
    email: 'user@sode-edu.in',
    display_name: 'Test User',
    role: 'FACULTY',
    department_id: 'dept_cse',
    department_code: 'CSE',
    department_name: 'Computer Science',
    is_active: true,
    assigned_roles: ['FACULTY'],
    ...overrides,
  };
}

test('4. Fresh login for historical Principal succeeds despite default Faculty selection', async () => {
  const activeRoleHistory: Array<string | null> = [];
  let validateCalled = false;

  const user = await resolveAuthenticatedIdentity({
    idToken: 'tok_prin',
    selectedUiRole: 'Faculty', // LoginForm default
    storedUiRole: null,
    getAuthenticatedMe: async (_token, activeRole) => {
      assert.equal(activeRole, undefined);
      return makeMePayload({
        uid: 'hist_prin',
        email: 'principal@sode-edu.in',
        display_name: 'Principal',
        role: 'PRINCIPAL',
        department_id: null,
        assigned_roles: ['PRINCIPAL'],
      });
    },
    validateSelectedRole: async () => {
      validateCalled = true;
      throw new Error('Should not validate Faculty for historical-only Principal');
    },
    setActiveRole: (r) => activeRoleHistory.push(r),
  });

  assert.equal(validateCalled, false);
  assert.equal(user.role, 'Principal');
  assert.equal(user.backendRole, 'PRINCIPAL');
  assert.equal(getDashboardViewForRole(user.role), 'principal-dashboard');
  assert.deepEqual(activeRoleHistory, [null, 'PRINCIPAL']);
});

test('5. Fresh login for historical Student succeeds despite default Faculty selection', async () => {
  const activeRoleHistory: Array<string | null> = [];
  let validateCalled = false;

  const user = await resolveAuthenticatedIdentity({
    idToken: 'tok_stu',
    selectedUiRole: 'Faculty',
    storedUiRole: null,
    getAuthenticatedMe: async () =>
      makeMePayload({
        uid: 'hist_stu',
        email: 'student@sode-edu.in',
        display_name: 'Student Viewer',
        role: 'STUDENT_VIEWER',
        department_id: null,
        assigned_roles: ['STUDENT_VIEWER'],
      }),
    validateSelectedRole: async () => {
      validateCalled = true;
      throw new Error('Should not validate Faculty for historical-only Student');
    },
    setActiveRole: (r) => activeRoleHistory.push(r),
  });

  assert.equal(validateCalled, false);
  assert.equal(user.role, 'Student');
  assert.equal(user.backendRole, 'STUDENT_VIEWER');
  assert.equal(getDashboardViewForRole(user.role), 'student-dashboard');
  assert.deepEqual(activeRoleHistory, [null, 'STUDENT_VIEWER']);
});

test('6. Existing Principal and Student sessions resolve cleanly even with stale storedUiRole', async () => {
  const prin = await resolveAuthenticatedIdentity({
    idToken: 'tok_prin',
    selectedUiRole: undefined,
    storedUiRole: 'Faculty',
    getAuthenticatedMe: async () =>
      makeMePayload({ uid: 'p1', role: 'PRINCIPAL', assigned_roles: ['PRINCIPAL'], department_id: null }),
    validateSelectedRole: async () => {
      throw new Error('Should not fail historical session restore');
    },
    setActiveRole: () => {},
  });
  assert.equal(prin.role, 'Principal');

  const stu = await resolveAuthenticatedIdentity({
    idToken: 'tok_stu',
    selectedUiRole: undefined,
    storedUiRole: 'Faculty',
    getAuthenticatedMe: async () =>
      makeMePayload({ uid: 's1', role: 'STUDENT_VIEWER', assigned_roles: ['STUDENT_VIEWER'], department_id: null }),
    validateSelectedRole: async () => {
      throw new Error('Should not fail historical session restore');
    },
    setActiveRole: () => {},
  });
  assert.equal(stu.role, 'Student');
});

test('7. Operational Faculty login validates matching role and rejects mismatched role', async () => {
  let validatedRoleArg: string | null = null;
  const okUser = await resolveAuthenticatedIdentity({
    idToken: 'tok_fac',
    selectedUiRole: 'Faculty',
    getAuthenticatedMe: async () => makeMePayload({ role: 'FACULTY', assigned_roles: ['FACULTY'] }),
    validateSelectedRole: async (selectedRole) => {
      validatedRoleArg = selectedRole;
      return { active_role: 'FACULTY' };
    },
    setActiveRole: () => {},
  });
  assert.equal(validatedRoleArg, 'FACULTY');
  assert.equal(okUser.role, 'Faculty');

  await assert.rejects(
    () =>
      resolveAuthenticatedIdentity({
        idToken: 'tok_fac',
        selectedUiRole: 'Dean',
        getAuthenticatedMe: async () => makeMePayload({ role: 'FACULTY', assigned_roles: ['FACULTY'] }),
        validateSelectedRole: async (selectedRole) => {
          assert.equal(selectedRole, 'DEAN');
          throw new Error('The selected institutional role does not match your assigned role.');
        },
        setActiveRole: () => {},
      }),
    /does not match your assigned role/
  );
});

test('8. HOD and Coordinator logins validate selected role and cannot override backend role', async () => {
  const hod = await resolveAuthenticatedIdentity({
    idToken: 'tok_hod',
    selectedUiRole: 'HOD',
    getAuthenticatedMe: async () => makeMePayload({ role: 'HOD', assigned_roles: ['HOD'] }),
    validateSelectedRole: async (selectedRole) => {
      assert.equal(selectedRole, 'HOD');
      return { active_role: 'HOD' };
    },
    setActiveRole: () => {},
  });
  assert.equal(hod.role, 'HOD');
  assert.equal(getDashboardViewForRole(hod.role), 'hod-dashboard');

  const coord = await resolveAuthenticatedIdentity({
    idToken: 'tok_dc',
    selectedUiRole: 'Department Coordinator',
    getAuthenticatedMe: async () =>
      makeMePayload({ role: 'DEPARTMENT_COORDINATOR', assigned_roles: ['DEPARTMENT_COORDINATOR'] }),
    validateSelectedRole: async (selectedRole) => {
      assert.equal(selectedRole, 'DEPARTMENT_COORDINATOR');
      return { active_role: 'DEPARTMENT_COORDINATOR' };
    },
    setActiveRole: () => {},
  });
  assert.equal(coord.role, 'Department Coordinator');
  assert.equal(getDashboardViewForRole(coord.role), 'dept-coordinator-dashboard');
});
